#!/usr/bin/env python3
"""Пропуск вступних заставок (логотипи видавців / рушія) — перемикач «Пропуск заставок».

  intro.py apply  <appid> [args гри…]   — застосувати (або прибрати, якщо вимкнено / безпечний режим)
  intro.py remove <appid> [args гри…]   — прибрати

Відомі ігри — intro_skip.json (джерело — PCGamingWiki): перейменування конкретних файлів відео
(*.autofps-skip, відкат — назад) або рядки в ini. Інші ігри на Unreal — загальний спосіб PCGW:
порожній StartupMovies у Game.ini. Ігри з античитом не чіпаємо. Після оновлення гри Steam повертає
файли — тоді наступний запуск перейменує їх знову."""
import glob
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402
import autotune as T  # noqa: E402

SUFFIX = ".autofps-skip"
STATE_FILE = os.path.join(C.CFG_DIR, "intro_state.json")
UE_SECTION = "/Script/MoviePlayer.MoviePlayerSettings"
UE_KEYS = {"bWaitForMoviesToComplete": "False", "bMoviesAreSkippable": "True", "StartupMovies": ""}


def db():
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "intro_skip.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _inside(base, path):
    base, path = os.path.realpath(base), os.path.realpath(path)
    return path == base or path.startswith(base + os.sep)


def _read_lines(path):
    try:
        import safe_io                         # 1.0: байти не-UTF-8 не губляться, BOM / CRLF — при записі
        return safe_io.read_lines(path)[0]
    except OSError:
        return []


def _section_values(lines, section, keys):
    """Поточні значення ключів у секції (None — ключа немає)."""
    cur, out = None, {k: None for k in keys}
    for ln in lines:
        s = ln.strip()
        if s.startswith("[") and s.endswith("]"):
            cur = s[1:-1]
            continue
        if cur is not None and cur.lower() == section.lower() and "=" in s and not s.startswith((";", "#")):
            k, v = s.split("=", 1)
            if k.strip() in out:
                out[k.strip()] = v.strip()
    return out


def _remove_keys(lines, section, keys):
    cur, out = None, []
    for ln in lines:
        s = ln.strip()
        if s.startswith("[") and s.endswith("]"):
            cur = s[1:-1]
        elif cur is not None and cur.lower() == section.lower() and "=" in s and s.split("=", 1)[0].strip() in keys:
            continue
        out.append(ln)
    # порожня секція, яку створили ми, — геть
    res, i = [], 0
    while i < len(out):
        s = out[i].strip()
        if s.startswith("[") and s.endswith("]") and s[1:-1].lower() == section.lower():
            j = i + 1
            while j < len(out) and not out[j].strip():
                j += 1
            if j >= len(out) or (out[j].strip().startswith("[") and out[j].strip().endswith("]")):
                while res and not res[-1].strip():
                    res.pop()
                i = j
                continue
        res.append(out[i])
        i += 1
    return res


def _write(path, lines):
    import safe_io                             # 1.0: атомарно, з fsync, тим самим кодуванням і правами
    os.makedirs(os.path.dirname(path), exist_ok=True)
    safe_io.write_lines(path, lines, respect_ro=False)


def _ini_apply(path, section, keys, prev):
    """Записати keys у секцію; prev — збережені колишні значення (заповнюємо лише раз)."""
    lines = _read_lines(path)
    cur = _section_values(lines, section, keys)
    if all(cur[k] == v for k, v in keys.items()):
        return prev or cur
    if not prev:
        prev = cur
    sec = next((ln.strip()[1:-1] for ln in lines if ln.strip().lower() == f"[{section.lower()}]"), section)
    _write(path, T.patch_ini(lines, {sec: keys}))
    return prev


def _ini_revert(path, section, prev):
    lines = _read_lines(path)
    if not lines:
        return
    back = {k: v for k, v in (prev or {}).items() if v is not None}
    gone = [k for k, v in (prev or {}).items() if v is None]
    if gone:
        lines = _remove_keys(lines, section, gone)
    if back:
        sec = next((ln.strip()[1:-1] for ln in lines if ln.strip().lower() == f"[{section.lower()}]"), section)
        lines = T.patch_ini(lines, {sec: back})
    _write(path, lines)


def _ue_game_ini(install, compat):
    gus = T.UnrealAdapter(install, compat, {}).locate()
    return os.path.join(os.path.dirname(gus), "Game.ini") if gus else None


def remove(appid, log=print):
    st = C.load_json(STATE_FILE, {})
    e = st.pop(str(appid), None)
    if not e:
        return
    for rel in e.get("renamed", []):
        p = os.path.join(e.get("install", ""), rel)
        if os.path.isfile(p + SUFFIX) and not os.path.exists(p):
            os.rename(p + SUFFIX, p)
        elif os.path.isfile(p + SUFFIX):
            os.remove(p + SUFFIX)                # оновлення гри вже повернуло свіжий оригінал
    if e.get("ini"):
        _ini_revert(e["ini"]["path"], e["ini"]["section"], e["ini"].get("prev"))
    C.save_json(STATE_FILE, st)
    log(f"заставки {appid}: повернуто як було")


def apply(appid, args, log=print):
    appid = str(appid)
    settings = C.settings_for(appid)
    install = T.find_install(args)
    if not install or not os.path.isdir(install):
        return
    import fsr_common as F
    ac = F.has_anticheat(install) or C.game_facts(appid).get("ac")
    if not settings.get("skip_intros", False) or ac:
        remove(appid, log)
        return
    compat = T.find_compat(appid)
    ER = None
    try:                                   # уроки падінь / правила рушія (0.92)
        import engine_rules as ER
        ok, why, _w = ER.allowed(appid, "intro_skip", ER.context(appid, install, compat, scan_ue="cache"))
        if not ok:
            remove(appid, log)
            log(f"заставки {appid}: не пропускаю — {why}")
            return
    except Exception:  # noqa: BLE001
        ER = None
    rec = db().get(appid) or {}
    st = C.load_json(STATE_FILE, {})
    e = st.get(appid) or {"install": install, "renamed": []}
    e["install"] = install
    n = 0
    for pat in rec.get("rename", []):
        for p in glob.glob(os.path.join(install, pat)):
            if p.endswith(SUFFIX) or not os.path.isfile(p) or not _inside(install, p):
                continue
            os.replace(p, p + SUFFIX)          # оновлення гри повернуло файл — свіжіша копія
            rel = os.path.relpath(p, install)
            if rel not in e["renamed"]:
                e["renamed"].append(rel)
            n += 1
    ini = None
    if rec.get("ini"):
        r = rec["ini"]
        ini = {"path": os.path.join(T.user_root(compat), *r["file"].split("/")), "section": r["section"], "keys": r["keys"]}
    elif not rec and T.UnrealAdapter.detect(install):
        path = _ue_game_ini(install, compat)
        if path:
            ini = {"path": path, "section": UE_SECTION, "keys": UE_KEYS}
    if ini and os.path.isdir(os.path.dirname(ini["path"])):
        prev = (e.get("ini") or {}).get("prev") if (e.get("ini") or {}).get("path") == ini["path"] else None
        ini["prev"] = _ini_apply(ini["path"], ini["section"], ini["keys"], prev)
        e["ini"] = {k: ini[k] for k in ("path", "section", "prev")}
    if n or e.get("ini") or e["renamed"]:
        e["t"] = int(time.time())
        st[appid] = e
        C.save_json(STATE_FILE, st)
        if ER is not None:
            ER.mark(appid, "intro_skip", 1)
        how = "відомий спосіб" if rec else "загальний спосіб Unreal"
        log(f"заставки {appid}: {how}" + (f", перейменовано {n} файл(ів)" if n else ""))


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("apply", "remove"):
        print(__doc__)
        return 1
    appid = sys.argv[2]
    if not appid.isdigit():
        return 0
    try:
        if sys.argv[1] == "apply":
            apply(appid, sys.argv[3:])
        else:
            remove(appid)
    except Exception as e:  # noqa: BLE001
        print(f"intro: {e!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
