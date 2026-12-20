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


def prefix_busy(compat_or_pfx, proc="/proc"):
    """Чи працює щось у цьому префіксі Proton (wineserver чи процес гри з WINEPREFIX=<pfx>).
    Чужі префікси (Battle.net, інша гра) не рахуються. Невідомо (немає /proc) — False."""
    want = _pfx(compat_or_pfx)
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit()]
    except OSError:
        return False
    for pid in pids:
        try:
            with open(os.path.join(proc, pid, "environ"), "rb") as f:
                env = f.read()
        except OSError:
            continue                          # процес зник або чужий користувач
        for item in env.split(b"\0"):
            if item.startswith(b"WINEPREFIX="):
                val = item[len(b"WINEPREFIX="):].decode("utf-8", "replace").rstrip("/")
                if val and os.path.realpath(val) == want:
                    return True
                break
    return False
