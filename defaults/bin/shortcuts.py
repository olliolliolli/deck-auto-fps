#!/usr/bin/env python3
"""Ярлики не-Steam ігор (Battle.net, EA app, Lutris-експорт…) з shortcuts.vdf — лише читання.

Steam пише appid ярлика у VDF сам; запасний варіант — crc32(exe+name)|0x80000000 (як у Steam).
Параметри запуску ярлика змінює фронтенд через SteamClient (SetShortcutLaunchOptions) — файл
shortcuts.vdf AutoFPS ніколи не пише."""
import glob
import os
import re
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402

SHORTCUT_MIN = 0x80000000           # appid ярликів — верхня половина u32
LAUNCHER_RE = re.compile(r"battle\.net|blizzard", re.I)
NEXUS_RE = re.compile(r"xodus-nexus/shortcuts/launch-game\"?\s+\"?([a-f0-9]{16})\b")


def is_shortcut(appid):
    try:
        return int(appid) >= SHORTCUT_MIN
    except (TypeError, ValueError):
        return False


def parse_vdf(buf):
    """Бінарний VDF (shortcuts.vdf): 0 — об'єкт, 1 — рядок, 2 — int32, 7 — u64, 8 — кінець."""
    pos = 0

    def cstr():
        nonlocal pos
        e = buf.index(b"\0", pos)
        s = buf[pos:e].decode("utf-8", "replace")
        pos = e + 1
        return s

    def obj():
        nonlocal pos
        d = {}
        while pos < len(buf):
            t = buf[pos]
            pos += 1
            if t in (8, 0x0B):
                return d
            k = cstr()
            if t == 0:
                d[k] = obj()
            elif t == 1:
                d[k] = cstr()
            elif t == 2:
                d[k] = struct.unpack_from("<i", buf, pos)[0]
                pos += 4
            elif t == 7:
                d[k] = struct.unpack_from("<Q", buf, pos)[0]
                pos += 8
            else:
                raise ValueError(f"vdf: тип {t}")
        return d
    return obj()


def _steam_root():
    return os.path.join(C.HOME, ".local", "share", "Steam")


def shortcuts(root=None):
    """{appid: {appid, name, exe, start, opts, launcher}} з усіх користувачів Steam."""
    out = {}
    for p in glob.glob(os.path.join(root or _steam_root(), "userdata", "*", "config", "shortcuts.vdf")):
        try:
            with open(p, "rb") as f:
                data = parse_vdf(f.read())
        except (OSError, ValueError, IndexError, struct.error):
            continue
        for e in (data.get("shortcuts") or {}).values():
            if not isinstance(e, dict):
                continue
            e = {str(k).lower(): v for k, v in e.items()}
            exe = str(e.get("exe", "")).strip().strip('"')
            name = str(e.get("appname", "")).strip()
            a = e.get("appid") or 0
            a = (int(a) & 0xFFFFFFFF) if a else (zlib.crc32((str(e.get("exe", "")) + name).encode()) | SHORTCUT_MIN)
            if not name or a < SHORTCUT_MIN:
                continue
            out[a] = {"appid": a, "name": name, "exe": exe,
                      "start": str(e.get("startdir", "")).strip().strip('"'),
                      "opts": str(e.get("launchoptions", "")),
                      "launcher": "battlenet" if LAUNCHER_RE.search(exe + " " + name) else ""}
            m = NEXUS_RE.search(out[a]["opts"])
            if m:
                out[a].update(launcher="nexus", nexus_id=m.group(1))
    return out


def get(appid, root=None):
    try:
        return shortcuts(root).get(int(appid))
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    for a, s in sorted(shortcuts().items()):
        print(a, s["launcher"] or "-", s["name"], "|", s["exe"], "|", s["opts"][:120])
