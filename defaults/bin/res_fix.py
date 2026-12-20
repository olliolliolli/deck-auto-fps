#!/usr/bin/env python3
"""AutoFPS · роздільність, збережена в САМІЙ грі, — під поточний екран.

Гра, запущена на телевізорі, часто зберігає у власних налаштуваннях 16:9 (напр. 1920×1080),
і потім на екрані консолі (16:10) йде з чорними смугами — і навпаки. Перед запуском гри
(через журнал змін, тож відкочується при падінні) виправляємо пари «ширина/висота» у:
  * реєстрі Proton (pfx/user.reg): FullscreenWidth/Height, ResolutionWidth/Height, ScreenWidth/Height…
  * Unreal: GameUserSettings.ini — ResolutionSizeX/Y, LastUserConfirmedResolutionSizeX/Y,
    DesiredScreenWidth/Height
  * портах Feral: preferences — FullscreenWidth/Height, WindowWidth/Height…
Змінюємо лише значення, у яких співвідношення сторін не збігається з екраном (> 3%).

CLI:  python3 res_fix.py <appid> <команда гри…>          — перед грою: під поточний екран
      python3 res_fix.py restore <appid> <команда гри…>  — після гри: назад під екран консолі
Так гра завжди зберігає 16:10, а на телевізорі отримує 16:9 лише на час гри.
"""
import glob
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402
import safe_io as S  # noqa: E402

PAIRS = [("FullscreenWidth", "FullscreenHeight"), ("ResolutionWidth", "ResolutionHeight"),
         ("ScreenWidth", "ScreenHeight"), ("WindowWidth", "WindowHeight"),
         ("UserWindowWidth", "UserWindowHeight"), ("ResolutionSizeX", "ResolutionSizeY"),
         ("LastUserConfirmedResolutionSizeX", "LastUserConfirmedResolutionSizeY"),
         ("DesiredScreenWidth", "DesiredScreenHeight")]
STD_16_9 = [(1280, 720), (1600, 900), (1920, 1080), (2560, 1440), (3840, 2160)]
STD_16_10 = [(1280, 800), (1440, 900), (1680, 1050), (1920, 1200), (2560, 1600)]


def _write_atomic(path, lines, fmt=None):
    """Реєстр префікса / налаштування гри — атомарно (обрив / timeout не лишить обрізаний файл), тим самим
    кодуванням і кінцями рядків (safe_io)."""
    S.write_lines(path, lines, fmt)


def _read_lines(path):
    return S.read_lines(path)


PREFIX_WAIT_S = 6.0     # restore: скільки чекати, поки Proton саме цієї гри закриється (timeout обгортки — 10 с)


def wait_prefix_free(compat, wait_s=PREFIX_WAIT_S, sleep=None):
    """Чекати, поки в префіксі цієї гри не лишиться wineserver / процесів (чужі префікси не рахуються).
    True — вільний. Поки wineserver живий, Wine тримає реєстр у пам'яті й перезапише user.reg при виході."""
    import time
    sleep = sleep or time.sleep
    t = 0.0
    while S.prefix_busy(compat):
        if t >= wait_s:
            return False
        sleep(0.5)
        t += 0.5
    return True


def panel_size(drm=None):
    drm = drm or C.DRM
    for p in sorted(glob.glob(os.path.join(drm, "card*-eDP-*", "modes"))):
        try:
            with open(p, encoding="utf-8") as f:
                m = re.match(r"^(\d+)x(\d+)", f.readline().strip())
            if m:
                return int(m.group(1)), int(m.group(2))
        except OSError:
            pass
    return None


def screen(drm=None):
    """(ширина, висота) екрана, на якому зараз буде гра."""
    ext = C.external_display(drm)
    if ext and ext.get("w"):
        cap = C.load_json(C.SETTINGS_FILE, {}).get("tv_max_height", 1080)
        return C.tv_render_size(ext, cap)
    return panel_size(drm)


def target_for(w, h, scr, appid=None, res_file=None, quiet=None, quiet_back=None):
    """Нова роздільність для збереженої (w, h) або None, якщо співвідношення вже правильне.
    quiet=(1440, 900) — тихий режим, вимоглива гра: на екрані консолі гра має взяти саме її (інакше
    збережені 1920×1200 перекриють роздільність Steam); лише замість більшої — 1280×800 гравця не
    піднімаємо. quiet_back=(1440, 900) — тихий режим для гри більше не діє: наше 1440×900 назад на екран
    консолі (лише те, що записав сам res_fix, — див. _quiet_args)."""
    if not (w and h and scr):
        return None
    sw, sh = scr
    if quiet and abs((w / h) - (sw / sh)) / (sw / sh) <= 0.03 and w * h > quiet[0] * quiet[1] \
            and abs(quiet[0] / quiet[1] - sw / sh) / (sw / sh) <= 0.03:
        return tuple(quiet)
    if quiet_back and (w, h) == tuple(quiet_back) and not quiet:
        return sw, sh
    if abs((w / h) - (sw / sh)) / (sw / sh) <= 0.03 and w <= sw and h <= sh:
        return None                     # і форма, і розмір уже підходять
    want = sw / sh
    manual = C.load_json(res_file, {}).get(str(appid)) if res_file and appid else None
    if manual and re.match(r"^\d+x\d+$", manual):
        mw, mh = (int(x) for x in manual.split("x"))
        if C.external_display() and abs(want - 16 / 9) < 0.05:
            mw, mh = (int(x) for x in C.dock_resolution(manual, sh).split("x"))
        if abs(mw / mh - want) / want <= 0.03:
            return mw, mh
    std = STD_16_9 if abs(want - 16 / 9) < 0.05 else STD_16_10 if abs(want - 1.6) < 0.05 else None
    if std:
        # та сама «величина» картинки: найближча стандартна за шириною, не більша за екран
        fit = [r for r in std if r[0] <= sw and r[1] <= sh] or [std[0]]
        return min(fit, key=lambda r: abs(r[0] - w))
    nh = int(round(w / want / 2)) * 2
    return (w, nh) if nh <= sh else (sw, sh)


# ------------------------------------------------------------------ формати

# appid → «1440x900», яку res_fix сам записав у налаштування гри (тихий режим). Назад на рідну повертаємо
# лише її: 1440×900, вибрану самим гравцем (у меню гри чи «Роздільність гри»), не чіпаємо
QUIET_MARK = os.path.join(C.CFG_DIR, "quiet_res_fix.json")


def _quiet_args(appid, restore=False, drm=None, final=False):
    """(quiet, quiet_back) для target_for: тихий режим — лише на екрані консолі (ТВ має свою логіку).
    Поки 1440×900 для гри діє, після сесії її не відкочуємо (наступний запуск — знову 900p);
    final=True — «Повернути все»: відкотити нашу 1440×900, навіть якщо тихий режим ще діє."""
    try:
        mark = C.load_json(QUIET_MARK, {}).get(str(appid))
        back = tuple(int(x) for x in mark.split("x")) \
            if isinstance(mark, str) and re.match(r"^\d+x\d+$", mark) else None
        if back and C.load_json(os.path.join(C.CFG_DIR, "resolution.json"), {}).get(str(appid)):
            back = None                 # роздільність гри вибрав гравець — тепер вона його
        if final:
            return None, back
        cur = C.quiet_res_for(appid, external=False)
        if restore:
            return None, None if cur else back
        if C.external_display(drm):
            return None, None
        return (tuple(int(x) for x in cur.split("x")) if cur else None), None if cur else back
    except Exception:  # noqa: BLE001 — гру запускаємо за будь-яких умов
        return None, None


def _quiet_mark_update(appid):
    """Після запуску res_fix: записали 1440×900 — запам'ятати; повертали — забути."""
    q, qb = QUIET.get(str(appid), (None, None))
    wrote = str(appid) in QUIET_SET
    if not (qb or (q and wrote)):
        return
    try:
        marks = C.load_json(QUIET_MARK, {})
        if q and wrote:
            marks[str(appid)] = "x".join(map(str, q))
        elif qb:
            marks.pop(str(appid), None)
        C.save_json(QUIET_MARK, marks)
    except Exception:  # noqa: BLE001
        pass


QUIET = {}       # appid → (quiet, quiet_back) на час одного запуску res_fix
QUIET_SET = set()   # appid, яким цей запуск записав 1440×900


def _fix_lines(lines, val_re, fmt, scr, appid, res_file, log, where):
    """Знайти пари ширина/висота в межах одного блоку (секції) і виправити."""
    found = {}
    for i, line in enumerate(lines):
        m = val_re.match(line)
        if m:
            found[m.group("k")] = (i, m)
    changed = False
    for kw, kh in PAIRS:
        if kw in found and kh in found:
            (iw, mw), (ih, mh) = found[kw], found[kh]
            try:
                w, h = fmt["get"](mw), fmt["get"](mh)
            except ValueError:
                continue
            q, qb = QUIET.get(str(appid), (None, None))
            t = target_for(w, h, scr, appid, res_file, q, qb)
            if t:
                if q and tuple(t) == tuple(q):
                    QUIET_SET.add(str(appid))
                lines[iw] = fmt["set"](mw, t[0])
                lines[ih] = fmt["set"](mh, t[1])
                log(f"роздільність у грі: {where} {kw}/{kh} {w}×{h} → {t[0]}×{t[1]}")
                changed = True
    return changed


def _sections(lines, is_header):
    start = 0
    for i, line in enumerate(lines):
        if is_header(line) and i > start:
            yield start, i
            start = i
    yield start, len(lines)


def fix_reg(path, scr, appid=None, res_file=None, log=print):
    lines, fmt = _read_lines(path)
    val = re.compile(r'^"(?P<k>[A-Za-z]+)"=dword:(?P<v>[0-9a-fA-F]{8})(?P<e>\s*)$')
    vfmt = {"get": lambda m: int(m.group("v"), 16),
            "set": lambda m, n: f'"{m.group("k")}"=dword:{n:08x}{m.group("e")}'}
    changed = False
    for a, b in _sections(lines, lambda s: s.startswith("[")):
        head = lines[a]
        if not head.startswith("[Software\\\\") or re.match(r"^\[Software\\\\(Wine|Microsoft|Valve)", head):
            continue
        part = lines[a:b]
        if _fix_lines(part, val, vfmt, scr, appid, res_file, log, "реєстр"):
            lines[a:b] = part
            changed = True
    if changed:
        _write_atomic(path, lines, fmt)
    return changed


def fix_ini(path, scr, appid=None, res_file=None, log=print):
    lines, fmt = _read_lines(path)
    val = re.compile(r"^(?P<k>[A-Za-z]+)=(?P<v>\d+)(?P<e>\s*)$")
    vfmt = {"get": lambda m: int(m.group("v")),
            "set": lambda m, n: f"{m.group('k')}={n}{m.group('e')}"}
    changed = False
    for a, b in _sections(lines, lambda s: s.startswith("[")):
        part = lines[a:b]
        if _fix_lines(part, val, vfmt, scr, appid, res_file, log, os.path.basename(path)):
            lines[a:b] = part
            changed = True
    if changed:
        _write_atomic(path, lines, fmt)
    return changed


def fix_feral(path, scr, appid=None, res_file=None, log=print):
    lines, fmt = _read_lines(path)
    val = re.compile(r'^(?P<p>\s*<value name=")(?P<k>[A-Za-z]+)(?P<q>" type="integer">)(?P<v>\d+)(?P<e></value>\s*)$')
    vfmt = {"get": lambda m: int(m.group("v")),
            "set": lambda m, n: f"{m.group('p')}{m.group('k')}{m.group('q')}{n}{m.group('e')}"}
    changed = False
    for a, b in _sections(lines, lambda s: "<key " in s):
        part = lines[a:b]
        if _fix_lines(part, val, vfmt, scr, appid, res_file, log, "Feral"):
            lines[a:b] = part
            changed = True
    if changed:
        _write_atomic(path, lines, fmt)
    return changed


def run(appid, args, drm=None, compat=None, log=print, restore=False, final=False):
    """restore=True — після виходу з гри: роздільність у грі назад під екран консолі (16:10).
    final=True (з restore) — «Повернути все»: і 1440×900 тихого режиму назад на рідну."""
    if C.load_json(C.SETTINGS_FILE, {}).get("dock_auto", True) is False:
        return 0
    scr = panel_size(drm) if restore else screen(drm)
    if not scr or str(appid) in ("", "0"):
        return 0
    QUIET[str(appid)] = _quiet_args(appid, restore, drm, final=final)
    QUIET_SET.discard(str(appid))
    try:
        return _run(appid, args, scr, compat, log, restore=restore)
    finally:
        _quiet_mark_update(appid)


def _run(appid, args, scr, compat, log, restore=False):
    res_file = os.path.join(C.CFG_DIR, "resolution.json")
    compat = compat or os.environ.get("AUTOFPS_COMPAT") or os.environ.get("STEAM_COMPAT_DATA_PATH") or \
        os.path.join(C.HOME, ".local/share/Steam/steamapps/compatdata", str(appid))
    n = 0
    reg = os.path.join(compat, "pfx", "user.reg")
    if os.path.isfile(reg) and restore and not wait_prefix_free(compat):
        # 1.0: чекали саме wineserver ЦЬОГО префікса — він ще живий і при виході перезапише user.reg
        log("роздільність у грі: Proton цієї гри ще працює — реєстр не чіпаю (повернеться після наступного запуску)")
    elif os.path.isfile(reg):
        n += fix_reg(reg, scr, appid, res_file, log)
        user = os.path.join(compat, "pfx", "drive_c", "users", "steamuser")
        for ini in glob.glob(os.path.join(user, "AppData", "Local", "*", "Saved", "Config", "*",
                                          "GameUserSettings.ini")):
            n += fix_ini(ini, scr, appid, res_file, log)
    install = os.environ.get("AUTOFPS_INSTALL") or None
    for a in ([] if install else args):
        m = re.search(r"(.*/steamapps/common/[^/]+)", a)
        if m:
            install = m.group(1)
            break
    try:
        import generic_settings as G
        for _fmt, p in G.native_candidates(install):
            n += fix_feral(p, scr, appid, res_file, log)
    except Exception as e:  # noqa: BLE001
        log(f"роздільність у грі (Feral): {e!r}")
    return n


if __name__ == "__main__":
    if len(sys.argv) > 1:
        try:
            if sys.argv[1] == "restore":
                run(sys.argv[2], sys.argv[3:], restore=True)
            else:
                run(sys.argv[1], sys.argv[2:])
        except Exception as e:  # noqa: BLE001 — гру запускаємо за будь-яких умов
            print(f"res_fix error: {e!r}")
