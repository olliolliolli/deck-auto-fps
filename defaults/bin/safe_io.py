#!/usr/bin/env python3
"""Безпечний запис файлів ігор (1.0): налаштування гри, реєстр префікса, Engine.ini, boot.config.

* атомарно — тимчасовий файл у тій самій теці + fsync + os.replace: обрив посеред запису (timeout обгортки,
  вимкнення живлення) лишає або старий файл, або новий, але ніколи не обрізаний;
* те саме кодування — байти читаються як є, BOM і UTF-16 зберігаються, а байти не-UTF-8 (старі ini у
  Windows-1251 тощо) повертаються у файл без змін (surrogateescape), а не губляться;
* ті самі кінці рядків (CRLF / LF), права й власник файлу;
* файл «лише для читання», який зробили не ми, не перезаписуємо (як і раніше з open(…, "w")).

Тут же — перевірка, чи префікс Proton ще працює (wineserver саме ЦЬОГО префікса): поки він живий, Wine
тримає реєстр у пам'яті й перезапише user.reg при виході — писати туди марно й небезпечно."""
import os
import stat

TMP_SUFFIX = ".autofps.tmp"


class ReadOnly(PermissionError):
    """Файл «лише для читання» (не нами) — не перезаписуємо."""


# ------------------------------------------------------------------ кодування

def decode(raw):
    """Байти → (текст із «\\n», формат). Формат: {"enc", "bom", "nl"} — щоб записати назад так само."""
    bom, enc = b"", "utf-8"
    if raw[:3] == b"\xef\xbb\xbf":
        bom, enc = raw[:3], "utf-8"
    elif raw[:2] == b"\xff\xfe":
        bom, enc = raw[:2], "utf-16-le"
    elif raw[:2] == b"\xfe\xff":
        bom, enc = raw[:2], "utf-16-be"
    elif len(raw) >= 8 and raw[1::2].count(0) > len(raw) // 2 * 0.9:
        enc = "utf-16-le"                    # UTF-16 без BOM (Sekiro GraphicsConfig.xml)
    elif len(raw) >= 8 and raw[0::2].count(0) > len(raw) // 2 * 0.9:
        enc = "utf-16-be"
    body = raw[len(bom):]
    text = body.decode(enc, errors="surrogateescape" if enc == "utf-8" else "surrogatepass")
    nl = "\r\n" if "\r\n" in text else "\n"
    if nl == "\r\n":
        text = text.replace("\r\n", "\n")
    return text, {"enc": enc, "bom": bom, "nl": nl}


def encode(text, fmt=None):
    fmt = fmt or {"enc": "utf-8", "bom": b"", "nl": "\n"}
    if fmt.get("nl") == "\r\n":
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    enc = fmt.get("enc") or "utf-8"
    return (fmt.get("bom") or b"") + text.encode(enc, errors="surrogateescape" if enc == "utf-8"
                                                 else "surrogatepass")


def read_text(path):
    """(текст, формат); кінці рядків — «\\n» (формат пам'ятає CRLF)."""
    with open(path, "rb") as f:
        return decode(f.read())


def read_lines(path):
    """(рядки з «\\n» у кінці, формат)."""
    text, fmt = read_text(path)
    return text.splitlines(keepends=True), fmt


def file_format(path):
    """Формат наявного файлу (для запису «так само») або None."""
    try:
        return read_text(path)[1]
    except OSError:
        return None


def write_text(path, text, fmt=None, respect_ro=True):
    """Записати текст атомарно. fmt — з read_text; без нього — формат наявного файлу (UTF-8/LF для нового)."""
    if fmt is None:
        fmt = file_format(path)
    atomic_write(path, encode(text, fmt), respect_ro=respect_ro)


def write_lines(path, lines, fmt=None, respect_ro=True):
    write_text(path, "".join(lines), fmt, respect_ro=respect_ro)


# ------------------------------------------------------------------ атомарний запис

def _fsync_dir(folder):
    try:
        fd = os.open(folder or ".", os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write(path, data, respect_ro=True, mode=None):
    """Байти у файл: tmp у тій самій теці → fsync → права/власник оригіналу → os.replace → fsync теки.
    respect_ro — файл без права запису (його зробив «лише читання» гравець чи інша програма) не чіпаємо:
    ReadOnly. Свої заблоковані файли викликач спершу розблоковує (C.unlock_files)."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        st = None
    if st is not None and respect_ro and not os.access(path, os.W_OK):
        raise ReadOnly(13, "файл лише для читання", path)
    folder = os.path.dirname(os.path.abspath(path))
    tmp = path + TMP_SUFFIX
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if st is not None:
            try:
                os.chmod(tmp, stat.S_IMODE(st.st_mode))
            except OSError:
                pass
            if getattr(os, "geteuid", lambda: -1)() == 0:
                try:
                    os.chown(tmp, st.st_uid, st.st_gid)     # root не має лишити файл гри «своїм»
                except OSError:
                    pass
        elif mode is not None:
            os.chmod(tmp, mode)
        try:
            os.replace(tmp, path)
        except PermissionError:
            if st is None or os.access(path, os.W_OK):
                raise
            os.chmod(path, stat.S_IMODE(st.st_mode) | stat.S_IWRITE)   # Windows не замінює файл «лише читання»
            os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(folder)


def copy_atomic(src, dst, respect_ro=False):
    """Копія src поверх dst атомарно (повернення з резервної копії)."""
    with open(src, "rb") as f:
        atomic_write(dst, f.read(), respect_ro=respect_ro)


# ------------------------------------------------------------------ префікс Proton

def _pfx(compat_or_pfx):
    p = os.path.normpath(str(compat_or_pfx or ""))
    if os.path.basename(p) == "user.reg":
        p = os.path.dirname(p)
    if os.path.basename(p) != "pfx" and os.path.isdir(os.path.join(p, "pfx")):
        p = os.path.join(p, "pfx")
    return os.path.realpath(p)


def prefix_key(compat_or_pfx):
    """Порівнюваний ключ префікса: realpath теки compatdata/<id> БЕЗ кінцевого «/pfx» і слешів. Однаковий для
    WINEPREFIX=<compat>/pfx/, STEAM_COMPAT_DATA_PATH=<compat>, шляху через символьне посилання
    (/run/media/SDCard → /run/media/deck/SDCard) і для user.reg усередині pfx. Порожній шлях — ""."""
    raw = str(compat_or_pfx or "").strip()
    if not raw:
        return ""
    p = os.path.normpath(raw)
    if os.path.basename(p) == "user.reg":
        p = os.path.dirname(p)
    p = os.path.realpath(p)
    if os.path.basename(p) == "pfx":
        p = os.path.dirname(p)
    return p.rstrip("/") or "/"


_PREFIX_VARS = (b"WINEPREFIX=", b"STEAM_COMPAT_DATA_PATH=")


def _environ(proc, pid):
    try:
        with open(os.path.join(proc, pid, "environ"), "rb") as f:
            return f.read().split(b"\0")
    except OSError:
        return []                             # процес зник або чужий користувач


def prefix_busy(compat_or_pfx, proc="/proc"):
    """Чи працює щось у цьому префіксі Proton (wineserver чи процес гри з WINEPREFIX / STEAM_COMPAT_DATA_PATH
    цього префікса; шляхи порівнюються через prefix_key — кінцеві слеші, pfx чи compatdata, символьні посилання).
    Чужі префікси (Battle.net, інша гра) не рахуються. Невідомо (немає /proc) — False."""
    want = prefix_key(compat_or_pfx)
    if not want:
        return False
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit()]
    except OSError:
        return False
    for pid in pids:
        for item in _environ(proc, pid):
            for var in _PREFIX_VARS:
                if item.startswith(var):
                    val = item[len(var):].decode("utf-8", "replace")
                    if val.strip() and prefix_key(val) == want:
                        return True
    return False


def _unix_arg(arg):
    """Аргумент командного рядка процесу як шлях Unix: «Z:\\home\\…\\Game.exe» (Wine) → «/home/…/Game.exe»."""
    a = arg.strip().strip('"')
    if len(a) > 2 and a[1] == ":" and a[0] in "zZ" and a[2] in "\\/":
        a = a[2:]
    return a.replace("\\", "/")


def processes(proc="/proc"):
    """Знімок процесів для «чи запущена гра» без current.json (гра, запущена без обгортки AutoFPS):
    {"appids": {SteamAppId / STEAM_COMPAT_APP_ID / appid ярлика з SteamGameId}, "prefixes": {prefix_key},
    "paths": [realpath exe і аргументи командного рядка як шляхи Unix]}. Немає /proc — порожній."""
    out = {"appids": set(), "prefixes": set(), "paths": []}
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit() and d != str(os.getpid())]
    except OSError:
        return out
    for pid in pids:
        for item in _environ(proc, pid):
            k, _, v = item.partition(b"=")
            if not v:
                continue
            v = v.decode("utf-8", "replace").strip()
            if k in (b"SteamAppId", b"STEAM_COMPAT_APP_ID") and v.isdigit() and v != "0":
                out["appids"].add(v)
            elif k == b"SteamGameId" and v.isdigit() and v != "0":
                out["appids"].add(str(int(v) >> 32) if len(v) > 10 else v)
            elif k in (b"WINEPREFIX", b"STEAM_COMPAT_DATA_PATH"):
                out["prefixes"].add(prefix_key(v))
        try:
            out["paths"].append(os.path.realpath(os.path.join(proc, pid, "exe")))
        except OSError:
            pass
        try:
            with open(os.path.join(proc, pid, "cmdline"), "rb") as f:
                args = f.read().split(b"\0")
        except OSError:
            args = []
        out["paths"] += [_unix_arg(a.decode("utf-8", "replace")) for a in args if a and (b"/" in a or b"\\" in a)]
    out["prefixes"].discard("")
    return out


def game_busy(snap, appid="", install="", compat=""):
    """Чи запущена гра за знімком processes(): її appid в оточенні процесу, її префікс Proton або виконуваний
    файл / аргумент процесу з теки гри."""
    if not snap:
        return False
    if appid and str(appid) in snap.get("appids", ()):
        return True
    key = prefix_key(compat) if compat else ""
    if key and key in snap.get("prefixes", ()):
        return True
    inst = os.path.normpath(str(install or "")).replace("\\", "/").rstrip("/")
    if install and inst not in ("", ".", "/"):
        low = inst.lower() + "/"
        real = os.path.realpath(inst).replace("\\", "/").rstrip("/").lower() + "/"
        for p in snap.get("paths", ()):
            q = str(p).replace("\\", "/").lower()
            if q.startswith(low) or q.startswith(real):
                return True
    return False
