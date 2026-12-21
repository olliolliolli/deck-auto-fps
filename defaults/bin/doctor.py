#!/usr/bin/env python3
"""AutoFPS · самоперевірка: що налаштовано не так і як це виправити.

check(appid) повертає список пунктів:
  {"id", "level": "ok"|"warn"|"error", "title", "detail", "fix": id виправлення або None}
fix(fix_id) виконує виправлення й повертає (ok, повідомлення).
Модуль не залежить від Decky — його запускають і з тестів:  python3 doctor.py [appid]
"""
import glob
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402

HOME = os.path.expanduser("~")
LAUNCHER = os.path.join(HOME, ".local", "bin", "autofps-launch")
WRAPPER_LOG = os.path.join(C.CACHE_DIR, "wrapper.log")


def _item(id_, level, title, detail="", fix=None):
    return {"id": id_, "level": level, "title": title, "detail": detail, "fix": fix}


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except OSError:
        return ""


def _launch_options(appid):
    """Параметри запуску гри з localconfig.vdf усіх користувачів Steam (перший знайдений)."""
    pat = re.compile(r'^\s*"(\d+)"\s*$')
    for vdf in glob.glob(os.path.join(HOME, ".local/share/Steam/userdata/*/config/localconfig.vdf")):
        try:
            with open(vdf, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
        except OSError:
            continue
        cur = None
        for line in lines:
            m = pat.match(line)
            if m:
                cur = m.group(1)
                continue
            if cur == str(appid):
                m = re.match(r'\s*"LaunchOptions"\s+"(.*)"\s*$', line)
                if m:
                    return m.group(1)
    return None


def _check_launcher():
    if os.path.isfile(LAUNCHER) and os.access(LAUNCHER, os.X_OK):
        return _item("launcher", "ok", "Лаунчер AutoFPS на місці")
    return _item("launcher", "error", "Немає лаунчера AutoFPS",
                 "Без ~/.local/bin/autofps-launch ігри запускаються без AutoFPS.", "launcher")


def _check_mangohud():
    if shutil.which("mangohud") or os.path.isfile("/usr/bin/mangohud"):
        return _item("mangohud", "ok", "MangoHud встановлено")
    return _item("mangohud", "error", "MangoHud не знайдено",
                 "Без нього AutoFPS не бачить FPS. На SteamOS він є з коробки — "
                 "перевір, чи не видалено пакет або чи оновлено систему.")


def _check_fg():
    import mako
    if not os.path.isfile(mako.RUN):
        return _item("fg", "warn", "MAKO не встановлено",
                     "Генерацію кадрів робить MAKO. Встанови його на вкладці MAKO і натисни "
                     "«Встановити рендерер».")
    p = mako._profile(_read(mako.CONF))
    if p and int(p.get("base_fps_cap") or 0):
        return _item("fg", "warn", "MAKO теж обмежує FPS",
                     f"У MAKO стоїть власний ліміт кадрів ({p['base_fps_cap']}). Тоді ліміт тримають два "
                     "плагіни одночасно і FPS може «пиляти». Постав у MAKO «Base FPS cap» = 0 — "
                     "ліміт тримає AutoFPS.")
    if p and p.get("adaptive"):
        return _item("fg", "warn", "MAKO: адаптивний множник",
                     f"AutoFPS рахує ліміт за найбільшим множником ({p.get('adaptive_max_multiplier', 3)}×) — "
                     "реальні кадри гри можуть бути обмежені нижче, ніж треба. Для рівного ліміту краще "
                     "фіксований множник у вкладці MAKO.")
    return _item("fg", "ok", "Генерацію кадрів робить MAKO")


def _check_game(appid):
    out = []
    opts = _launch_options(appid)
    if opts is not None and "autofps-launch" not in opts:
        out.append(_item("wrapper", "error", "AutoFPS не підключено до цієї гри",
                         "У параметрах запуску немає ~/.local/bin/autofps-launch %command%.",
                         f"wrapper:{appid}"))
    elif opts is not None:
        out.append(_item("wrapper", "ok", "AutoFPS підключено до гри"))

    f = C.game_facts(appid)
    if f.get("ac"):
        out.append(_item("anticheat", "warn", f"У грі античит: {f['ac']}",
                         "FSR 4 Lite плагін ставить лише на твій ризик (вкладка FSR 4): у мережевій грі можливе "
                         "блокування або бан. Підбір FPS і графіки працює."))
    if f.get("ro"):
        out.append(_item("ro_hint", "ok", "PCGamingWiki: гра може скидати свої налаштування",
                         "Якщо графіка «повертається» після перезапуску — увімкни «Лише читання» для файлу "
                         "налаштувань у меню AutoFPS (у ньому можуть бути й звук та керування)."))
    if f:
        info = ", ".join(x for x in (f.get("e"), ("DirectX " + "/".join(f["dx"])) if f.get("dx") else "",
                                     "Vulkan" if f.get("vk") else "", f.get("up")) if x)
        if info:
            out.append(_item("facts", "ok", "PCGamingWiki: " + info[:120]))
    mode = _read(os.path.join(C.CFG_DIR, f"mode_{appid}"))
    if mode == "safe":
        what = "у безпечному режимі (AutoFPS нічого не змінює)"
        out.append(_item("mode", "warn", f"Гра запускається {what}",
                         "Режим знизився після двох швидких закриттів гри поспіль. Якщо гра вже "
                         "стабільна — поверни повний режим.", f"reset_mode:{appid}"))
    else:
        out.append(_item("mode", "ok", "Повний режим запуску"))

    tune = C.load_json(C.TUNE_FILE, {})
    entries = [v for k, v in tune.items() if k.startswith(f"{appid}:") and isinstance(v, dict)]
    e = entries[0] if entries else None
    if not e:
        out.append(_item("graphics", "warn", "Гру ще не запускали з AutoFPS",
                         "Запусти гру один раз — AutoFPS виміряє FPS і знайде налаштування графіки."))
    elif e.get("engine") == "unknown":
        out.append(_item("graphics", "warn", "Графіка гри не керується",
                         e.get("note") or "Файл налаштувань не знайдено.",
                         None if e.get("reason") == "settings_encrypted" else f"retry_graphics:{appid}"))
    else:
        name = {"opti_ratio": "роздільність рендеру FSR 4"}.get(e.get("engine"), e.get("engine"))
        out.append(_item("graphics", "ok", f"Графіка: {name}", e.get("config", "")))
    return out


def _check_log():
    text = _read(WRAPPER_LOG)
    if not text:
        return None
    last = text[text.rfind("=== Запуск гри"):] if "=== Запуск гри" in text else text[-4000:]
    errs = [ln.split("] ", 1)[-1] for ln in last.splitlines()
            if "з помилкою" in ln or "не пройшов перевірку" in ln or "не знайдено" in ln]
    if errs:
        return _item("log", "warn", "Під час останнього запуску були проблеми",
                     "; ".join(dict.fromkeys(errs))[:400])
    return _item("log", "ok", "Останній запуск без помилок")


def _check_enabled():
    if C.load_json(C.SETTINGS_FILE, {}).get("enabled", True) is False:
        return _item("enabled", "warn", "Керування FPS вимкнено",
                     "Перемикач «AutoFPS керує FPS» вимкнено: ліміт FPS, живлення й генерація кадрів "
                     "не керуються (графіка підбирається й так).", "enable_fps")
    return _item("enabled", "ok", "Керування FPS увімкнено")


def _check_sd_sleep():
    """SD-картка відвалюється після сну (SteamOS#2233, Legion Go S): у журналі ядра mmc … -110."""
    import subprocess
    try:
        env = {k: v for k, v in os.environ.items()
               if k not in ("LD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONHOME", "PYTHONPATH")}
        out = subprocess.run(["journalctl", "-k", "-b", "--no-pager", "-g", "mmc0.*(-110|stuck)"],
                             env=env, capture_output=True, text=True, timeout=5).stdout
    except Exception:  # noqa: BLE001
        return None
    if "mmc0" in out:
        return _item("sd_sleep", "warn", "SD-картка збоїть після сну",
                     "Після пробудження зчитувач SD не відповідав (відома проблема SteamOS на Legion Go S). "
                     "Гра з картки може зависнути після сну — ігри, які кладеш у сон, тримай на внутрішньому SSD.")
    return None


def _check_disk():
    """Диск з іграми й кешем шейдерів майже повний — ламаються оновлення й кеш шейдерів."""
    import subprocess
    home = os.path.expanduser("~")
    try:
        st = os.statvfs(home)
    except (OSError, AttributeError):          # AttributeError — не Linux (тести на ПК)
        return None
    used = 1 - st.f_bavail / max(1, st.f_blocks)
    if used < 0.9:
        return None
    free_gb = st.f_bavail * st.f_frsize / 2**30
    parts = []
    for label, rel in (("кеш шейдерів", ".local/share/Steam/steamapps/shadercache"),
                       ("AutoFPS", ".local/share/autofps")):
        try:
            out = subprocess.run(["du", "-sm", os.path.join(home, rel)], capture_output=True, text=True,
                                 timeout=8).stdout.split()
            if out:
                parts.append(f"{label} {int(out[0]) / 1024:.1f} ГБ")
        except Exception:  # noqa: BLE001
            pass
    return _item("disk", "warn", f"Диск заповнений на {used * 100:.0f}% (вільно {free_gb:.0f} ГБ)",
                 "Мало місця для оновлень і кешу шейдерів. " + (", ".join(parts) + ". " if parts else "") +
                 "Перенеси велику гру на SD: Steam → Налаштування → Сховище")


def _check_unused():
    """Гра Lossless Scaling — лише для Lossless (його прибрано): місце можна звільнити."""
    import glob as _g
    if _g.glob(os.path.expanduser("~/homebrew/plugins/*lsfg*")) or \
            _g.glob(os.path.expanduser("~/.local/share/vulkan/implicit_layer.d/*lsfg*")):
        return None                              # Decky LSFG-VK знову стоїть — йому гра потрібна
    for acf in _g.glob(os.path.expanduser("~/.local/share/Steam/steamapps/appmanifest_993090.acf")) + \
            _g.glob("/run/media/*/*/steamapps/appmanifest_993090.acf"):
        return _item("unused", "warn", "Lossless Scaling більше не потрібна",
                     "Генерацію кадрів тепер робить MAKO. Гру Lossless Scaling можна видалити в Steam")
    return None


LEFTOVERS_HINT = 500 * 2**20


def _check_leftovers():
    """Залишки видалених ігор (кеш шейдерів, префікси, теки) > 500 МБ — підказка; сам нічого не видаляє."""
    try:
        import cleanup
        total = cleanup.leftovers_total()
    except Exception:  # noqa: BLE001
        return None
    if total <= LEFTOVERS_HINT:
        return None
    return _item("cleanup", "warn", f"Залишки видалених ігор: щонайменше {total / 2**30:.1f} ГБ",
                 "Можна звільнити місце: «Сервіс» → «Прибирання» → «Сканувати». Без тебе нічого не видаляється")


def _check_charger():
    """Скільки дає зарядний блок: у батарею (power_now при заряді) + система (APU з hwmon + ~4 Вт).
    UCSI на Legion Go S не звітує потужність блока (0 В / 0 А) — рахуємо самі."""
    import glob as _g
    try:
        bat = next(iter(_g.glob("/sys/class/power_supply/BAT*")), None)
        if not bat or _read(os.path.join(bat, "status")) != "Charging":
            return None
        chg = int(_read(os.path.join(bat, "power_now")) or 0) / 1e6
        cap = int(_read(os.path.join(bat, "capacity")) or 0)
        apu = 0.0
        for h in _g.glob("/sys/class/hwmon/hwmon*"):
            if _read(os.path.join(h, "name")) == "amdgpu":
                for f in ("power1_input", "power1_average"):
                    v = _read(os.path.join(h, f))
                    if v.isdigit():
                        apu = int(v) / 1e6
                        break
        total = chg + apu + 4.0
    except (OSError, ValueError):
        return None
    if total < 50 and cap < 90 and chg < 10:
        return _item("charger", "warn", f"Зарядний блок дає ≈{total:.0f} Вт",
                     f"У батарею йде {chg:.0f} Вт, системі ≈{apu + 4:.0f} Вт. Оригінальний блок Legion Go S — 65 Вт: "
                     "перевір кабель (потрібен 5 А / 100 Вт) і підключення напряму, без хаба. "
                     "Повідомлення Steam «повільна зарядка» звідси")
    return _item("charger", "ok", f"Зарядка ≈{total:.0f} Вт (у батарею {chg:.0f} Вт)")


def check(appid=None):
    items = [_check_launcher(), _check_mangohud(), _check_fg(), _check_enabled()]
    if appid and str(appid) not in ("0", ""):
        items += _check_game(str(appid))
    sd = _check_sd_sleep()
    if sd:
        items.append(sd)
    ch = _check_charger()
    if ch:
        items.append(ch)
    for fn in (_check_disk, _check_unused, _check_leftovers):
        it = fn()
        if it:
            items.append(it)
    lg = _check_log()
    if lg:
        items.append(lg)
    return items


def fix(fix_id, install_launcher=None):
    """Виправлення, що не потребують Steam. Решту (wrapper) робить інтерфейс плагіна."""
    kind, _, appid = str(fix_id).partition(":")
    if kind == "launcher":
        if install_launcher is None:
            return False, "Лаунчер створює сам плагін — перезапусти Decky"
        install_launcher()
        return True, "Лаунчер AutoFPS створено"
    if kind == "enable_fps":
        st = C.load_json(C.SETTINGS_FILE, {})
        st["enabled"] = True
        C.save_json(C.SETTINGS_FILE, st)
        return True, "Керування FPS увімкнено"
    if kind == "reset_mode" and appid.isdigit():
        for fn in (f"mode_{appid}", f"fast_{appid}", f"safeprobe_{appid}", f"safeprobe_fail_{appid}"):
            try:
                os.remove(os.path.join(C.CFG_DIR, fn))
            except OSError:
                pass
        return True, "Повний режим повернуто — з наступного запуску"
    if kind == "retry_graphics" and appid.isdigit():
        try:
            with C.tune_lock(C.TUNE_FILE):           # 1.0.2: load → modify → save лише під замком
                tune = C.load_json(C.TUNE_FILE, {})
                for k, v in tune.items():
                    if k.startswith(f"{appid}:") and isinstance(v, dict) and v.get("engine") == "unknown":
                        for f in ("engine", "note", "reason", "generic_fmt", "config"):
                            v.pop(f, None)
                C.save_json(C.TUNE_FILE, tune)
        except C.LockTimeout:
            return False, "Дані підбору графіки зараз зайняті (запускається гра) — спробуй ще раз за хвилину"
        return True, "Пошук налаштувань графіки повториться при наступному запуску"
    return False, f"Невідоме виправлення: {fix_id}"


REPO = "olliolliolli/deck-auto-fps"
MAX_URL = 7500           # GitHub приймає URL до ~8 КБ


def _version():
    try:
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "package.json"), encoding="utf-8") as f:
            return json.load(f).get("version", "?")
    except (OSError, ValueError):
        return "?"


def report(appid=None, device=None):
    """Посилання «створити issue» з уже заповненим звітом: самоперевірка, відкати, кінець лога."""
    import urllib.parse
    items = check(appid)
    bad = [i for i in items if i["level"] != "ok"]
    lines = [f"**AutoFPS** {_version()} · пристрій: {device or '?'} · гра: {appid or '—'}", "",
             "### Самоперевірка"]
    lines += [f"- {i['level']}: {i['title']} — {i['detail']}" for i in bad] or ["- усе гаразд"]
    for name in ("last_rollback.json", "last_crash.json"):
        txt = _read(os.path.join(C.CACHE_DIR, name))
        if txt:
            lines += ["", f"### {name}", "```", txt[:600], "```"]
    if appid:
        tune = C.load_json(C.TUNE_FILE, {})
        e = {k: v for k, v in tune.items() if k.startswith(f"{appid}:")}
        if e:
            lines += ["", "### tune.json (ця гра)", "```", json.dumps(e, ensure_ascii=False)[:1200], "```"]
    head = "\n".join(lines)
    log_lines = _read(WRAPPER_LOG).splitlines()[-80:]
    title = "Проблема: " + (bad[0]["title"] if bad else f"гра {appid or '?'}")
    base = f"https://github.com/{REPO}/issues/new?title={urllib.parse.quote(title)}&body="
    # довжину міряємо вже закодованою (кирилиця в URL — у 6 разів довша)
    n = len(log_lines)
    while True:
        body = head
        if n:
            body += "\n\n### wrapper.log (кінець)\n```\n" + "\n".join(log_lines[-n:]) + "\n```"
        url = base + urllib.parse.quote(body)
        if len(url) <= MAX_URL or n == 0:
            break
        n = n // 2 if n > 8 else 0
    if len(url) > MAX_URL:
        url = base + urllib.parse.quote(head[:1200])
    return url


if __name__ == "__main__":
    print(json.dumps(check(sys.argv[1] if len(sys.argv) > 1 else None), ensure_ascii=False, indent=2))
