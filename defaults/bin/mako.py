#!/usr/bin/env python3
"""MAKO Frame Generation (github.com/eugeniosegala/MAKO, GPL-3): AutoFPS лише керує офіційною
установкою — версії, перевірка оновлень, множник генерації з його conf.toml. Код MAKO не копіюємо;
оновлення ставить сам Decky (utilities/install_plugin), налаштування пише сам MAKO через свій API."""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402

REPO = "eugeniosegala/MAKO"
API = f"https://api.github.com/repos/{REPO}/releases?per_page=15"
CHECK_TTL = 6 * 3600
PLUGIN_NAME = "MAKO - Frame Generation"
PLUGIN_DIR = os.path.join(C.HOME, "homebrew", "plugins", "Mako")
CONF = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(C.HOME, ".config"), "mako-render",
                    "conf.toml")
ENGINE = os.path.join(C.HOME, ".local", "share", "mako-render", "installed-engine.json")
RUN = os.path.join(C.HOME, ".local", "bin", "mako-run")


def state_file():
    return os.path.join(C.CFG_DIR, "mako.json")


def _vt(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3]) or (0,)


def plugin_version():
    for name in ("package.json", "plugin.json"):
        v = C.load_json(os.path.join(PLUGIN_DIR, name), {}).get("version")
        if v:
            return str(v)
    return None


def renderer_version():
    return C.load_json(ENGINE, {}).get("version")


def check_latest(force=False):
    """Останній plugin-v* реліз MAKO (кеш 6 год): {version, url, sha256, size, page, error}."""
    st = C.load_json(state_file(), {})
    lat = st.get("latest") or {}
    if not force and time.time() - lat.get("checked_at", 0) < CHECK_TTL:
        return lat
    try:
        import fsr_common as F
        rels = json.loads(F.http_get(API, timeout=20))
        best = None
        for rel in rels:
            tag = rel.get("tag_name", "")
            if not tag.startswith("plugin-v") or rel.get("draft") or rel.get("prerelease"):
                continue
            ver = tag[len("plugin-v"):]
            asset = next((a for a in rel.get("assets", [])
                          if re.fullmatch(r"MAKO-Decky-v[\d.]+\.zip", a.get("name", ""))), None)
            if asset and (best is None or _vt(ver) > _vt(best[0])):
                best = (ver, asset, rel.get("html_url", ""))
        if not best:
            raise RuntimeError("немає релізу plugin-v* з MAKO-Decky-*.zip")
        ver, asset, page = best
        d = str(asset.get("digest") or "")
        lat = {"version": ver, "url": asset["browser_download_url"], "size": int(asset.get("size") or 0),
               "sha256": d.split(":", 1)[1] if d.startswith("sha256:") else "", "page": page,
               "checked_at": time.time(), "error": ""}
    except Exception as e:  # noqa: BLE001
        lat = dict(lat, checked_at=time.time(), error=str(e)[:200])
    st["latest"] = lat
    C.save_json(state_file(), st)
    return lat


META = os.path.join(os.path.dirname(CONF), "profile-metadata.json")


def _profile(conf_text, power="handheld", appid=None):
    """Поля профілю MAKO для гри (профіль з її steam_app_id, інакше поточний), з
    [profile.handheld]/[profile.docked], якщо розділено за джерелом живлення."""
    try:
        import tomllib
        data = tomllib.loads(conf_text)
    except Exception:  # noqa: BLE001
        return {}
    cur = data.get("current_profile", "mako")
    if appid:
        meta = C.load_json(META, {})
        profs = meta.get("profiles", meta) if isinstance(meta, dict) else {}
        for name, m in (profs.items() if isinstance(profs, dict) else []):
            if isinstance(m, dict) and str(m.get("steam_app_id") or "") == str(appid):
                cur = name
                break
    prof = next((p for p in data.get("profile", []) if p.get("name") == cur), None) or {}
    variant = prof.get(power) if isinstance(prof.get(power), dict) else {}
    return {**{k: v for k, v in prof.items() if not isinstance(v, dict)}, **variant}


def own_profile(appid):
    """Чи має гра (ярлик) власний профіль MAKO і чи в ньому увімкнено FG. Без власного профілю
    mako-run бере Default — у ньому генерація кадрів може бути вимкнена."""
    meta = C.load_json(META, {})
    profs = meta.get("profiles", meta) if isinstance(meta, dict) else {}
    name = None
    for n, m in (profs.items() if isinstance(profs, dict) else []):
        if isinstance(m, dict) and str(m.get("steam_app_id") or "") == str(appid):
            name = n
            break
    text = C.read_text(CONF)

    def fg_of(p):
        if not p:
            return None
        return not (p.get("frame_generation_enabled") is False or p.get("frame_generation_provisioned") is False)
    # ярлик може прийти в MAKO з SteamAppId=0 — тоді діє Default («mako»): його FG теж важливий
    try:
        import tomllib
        data = tomllib.loads(text)
        dflt = next((x for x in data.get("profile", []) if x.get("name") == "mako"), None) or {}
        dflt = {**{k: v for k, v in dflt.items() if not isinstance(v, dict)},
                **(dflt.get("handheld") if isinstance(dflt.get("handheld"), dict) else {})}
    except Exception:  # noqa: BLE001
        dflt = {}
    own = _profile(text, "handheld", appid) if name else {}
    return {"own": bool(name), "fg": fg_of(own) if name else None, "name": name, "default_fg": fg_of(dflt)}


def profile(ac=False, appid=None):
    """Поля профілю MAKO для гри (для радника: performance_mode, flow_scale)."""
    return _profile(C.read_text(CONF), "docked" if ac else "handheld", appid)


RUNTIME_DIR = os.path.join(os.path.dirname(CONF), "runtime-state")


def has_base_cap():
    """MAKO 5.5+ має base_fps_cap — обмежувач справжніх кадрів гри перед генерацією."""
    return re.search(r"^\s*base_fps_cap\s*=", C.read_text(CONF), re.M) is not None


def cap_usable(ac=False, appid=None):
    """Чи можна вести ліміт через base_fps_cap: ключ є, а Adaptive / Dynamic Cadence Recovery вимкнені
    (зміна cap вимикає DCR у MAKO — у такому разі не чіпаємо)."""
    if not has_base_cap():
        return False
    p = profile(ac, appid) or {}
    return not p.get("adaptive") and not p.get("dynamic_cadence_recovery")


def _alive(pid):
    return os.path.exists(f"/proc/{pid}")


def runtime_state():
    """Свіжий стан рендерера MAKO живої гри (runtime-state/<pid>-…-frame-generation-….json) або None."""
    import glob
    best = None
    for p in glob.glob(os.path.join(RUNTIME_DIR, "*.json")):
        d = C.load_json(p, None)
        if not isinstance(d, dict) or d.get("role") not in (None, "frame-generation"):
            continue
        try:
            pid = int(d.get("pid") or 0)
            upd = int(d.get("updated_unix_ms") or 0)
        except (TypeError, ValueError):
            continue
        if pid > 0 and _alive(pid) and (best is None or upd > int(best.get("updated_unix_ms") or 0)):
            best = d
    return best


def cap_state(want):
    """live | pending | restart | adaptive | unsupported | unknown — чи діє base_fps_cap=want у грі."""
    st = runtime_state()
    if not st:
        return "unknown"
    req, app, pend = st.get("requested") or {}, st.get("applied") or {}, st.get("pending") or {}
    if "base_fps_cap" not in req and "base_fps_cap" not in app:
        return "unsupported"
    if req.get("adaptive") or req.get("dynamic_cadence_recovery"):
        return "adaptive"
    try:
        if int(app.get("base_fps_cap", -1)) == int(want):
            return "live"
    except (TypeError, ValueError):
        pass
    return "restart" if pend.get("process_restart") else "pending"


def multiplier(ac=False, appid=None):
    """Скільки кадрів на екрані на один кадр гри з MAKO (1 — генерацію вимкнено)."""
    p = _profile(C.read_text(CONF), "docked" if ac else "handheld", appid)
    if not p:
        return 2
    if p.get("frame_generation_enabled") is False or p.get("frame_generation_provisioned") is False:
        return 1
    if p.get("adaptive"):
        return max(2, int(p.get("adaptive_max_multiplier") or 2))
    return max(1, int(p.get("multiplier") or 2))


def mako_run_present():
    """Чи є ~/.local/bin/mako-run. Немає (MAKO видалено) — параметр запуску «mako-run … autofps-launch %command%»,
    який вставив AutoFPS, більше не запустить гру: інтерфейс прибирає mako-run з параметрів (1.0)."""
    return os.path.isfile(RUN)


_HDR = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")
_CAP = re.compile(r"^(\s*base_fps_cap\s*=\s*)(-?\d+)(.*)$")
_NAME = re.compile(r"""^\s*name\s*=\s*["']([^"']*)["']""")


def restore_caps(recs, conf=None):
    """Плагіна MAKO вже немає (його API недоступний) — повернути base_fps_cap у conf.toml напряму (1.0, перед
    видаленням AutoFPS). Лише там, де досі стоїть НАШЕ значення (гравець міг змінити сам). recs — записи
    mako_cap.json {ключ: {profile, mode, orig, ours}}; mode — shared | handheld | docked.
    Повертає (повернуто, пропущено) — списки «профіль/режим»."""
    conf = conf or CONF
    try:
        with open(conf, "rb") as f:
            raw = f.read()
    except OSError:
        return [], [f"{r.get('profile')}/{r.get('mode')}" for r in (recs or {}).values() if isinstance(r, dict)]
    import safe_io as S
    text, fmt = S.decode(raw)
    lines = text.split("\n")
    where, names, prof, sub = [], {}, -1, None   # для кожного рядка: (№ профілю, розділ)
    for ln in lines:
        m = _HDR.match(ln)
        if m:
            h = m.group(1).strip()
            if ln.lstrip().startswith("[[") and h == "profile":
                prof, sub = prof + 1, "shared"
            elif h in ("profile.handheld", "profile.docked") and prof >= 0:
                sub = h.split(".", 1)[1]
            else:
                sub = None
            where.append((None, None))
            continue
        where.append((prof, sub) if sub else (None, None))
        nm = _NAME.match(ln)
        if nm and sub == "shared" and prof >= 0:
            names[prof] = nm.group(1)
    done, skipped = [], []
    for r in (recs or {}).values():
        if not isinstance(r, dict):
            continue
        label = f"{r.get('profile')}/{r.get('mode')}"
        hit = False
        for i, ln in enumerate(lines):
            p, s = where[i]
            if p is None or names.get(p) != r.get("profile") or s != (r.get("mode") or "shared"):
                continue
            m = _CAP.match(ln)
            if not m:
                continue
            try:
                ours = int(r.get("ours"))
                orig = int(r.get("orig") or 0)
            except (TypeError, ValueError):
                break
            if int(m.group(2)) == ours:
                lines[i] = f"{m.group(1)}{orig}{m.group(3)}"
                hit = True
            break
        (done if hit else skipped).append(label)
    if done:
        S.write_text(conf, "\n".join(lines), fmt, respect_ro=False)
    return done, skipped


def status():
    lat = C.load_json(state_file(), {}).get("latest") or {}
    pv = plugin_version()
    return {"plugin": pv, "renderer": renderer_version(), "installed": bool(pv),
            "run": os.path.isfile(RUN), "latest": lat.get("version"), "url": lat.get("url", ""),
            "sha256": lat.get("sha256", ""), "check_error": lat.get("error", ""),
            "update": bool(pv and lat.get("version") and _vt(lat["version"]) > _vt(pv)),
            "name": PLUGIN_NAME}
