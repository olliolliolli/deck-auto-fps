#!/usr/bin/env python3
"""Проактивні правила за рушієм / API / апскейлером / античитом — уроки з інцидентів AutoFPS.

Два джерела:
  engine_rules.json (поруч, у плагіні) — перевірені розробником правила (кожне з інциденту);
  ~/.config/autofps/lessons.json        — уроки, які плагін записує сам після падінь.

Правило: {"id", "status": verified|inferred, "src", "why", "when": {умови через І}, "do": {дії}}.
Автоматично навчаються лише ОБМЕЖУВАЛЬНІ дії (вимкнути твік / не підвищувати / не вмикати),
ніколи «увімкнути щось». Гра запускається за будь-яких умов: помилка тут = правил немає.

  engine_rules.py launch <appid> <ENABLE_MAKO 0|1> [args…]   — для обгортки: MAKO=off / ARG=… / NOTE=…
  engine_rules.py show <appid> [install]                     — які правила діють (діагностика)
"""
import glob
import json
import mmap
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402

RULES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "engine_rules.json")
VARS = ("ue5_tweak", "clean_picture", "intro_skip", "hlx", "ll", "mako", "force_ini", "graphics_up")
# порядок повернення після падіння: спершу найменш підозріле
RETEST_ORDER = ("intro_skip", "clean_picture", "graphics_up", "force_ini", "mako", "hlx", "ue5_tweak", "ll")
STRONG = ("uecc", "coredump", "fast_exit")
NO_CONFIRM = {"hang", "fast_exit0"}             # самі по собі не підтверджують пункт на повторній перевірці      # слабкі сигнали (abnormal_end, rc) класових уроків не дають
# слабкі: abnormal_end (обгортка не дописала кінець), rc (код падіння), hang (кадри завмерли ≥ 15 с, 0.95),
# fast_exit0 (швидке закриття з кодом 0 — часто сам гравець, 0.95)
CLASS_CONFIRM_GAMES = 2                          # стільки РІЗНИХ ігор — і урок діє на весь клас
PROBATION_TTL = 60 * 86400
# 0.96: підозра цієї гри (одне падіння, не підтверджене) без зміни збірки — не назавжди: через SUSPECT_TTL
# пункт стає в чергу повторної перевірки (retest, по одному за запуск); нагляд (watch) — просто знімається
SUSPECT_TTL = 30 * 86400
LEVEL = {"on": 0, "probation": 1, "risk_only": 2, "off": 3}   # злиття: суворіше перемагає


def lessons_file():
    return os.path.join(C.CFG_DIR, "lessons.json")


def _cache_file():
    return os.path.join(C.CFG_DIR, "engine_cache.json")


UE_ASCII = re.compile(rb"[+][+]UE([45])[+]Release-([45])[.](\d+)")
UE_WIDE = re.compile(r"[+][+]UE([45])[+]Release-([45])[.](\d+)")


def _scan_exe(exe):
    try:
        with open(exe, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            hit = UE_ASCII.search(m)
            if hit:
                return f"{hit.group(2).decode()}.{hit.group(3).decode()}"
            i = m.find("++UE5+".encode("utf-16-le"))
            if i < 0:
                i = m.find("++UE4+".encode("utf-16-le"))
            if i >= 0:
                tail = bytes(m[i:i + 60]).decode("utf-16-le", "ignore")
                w = UE_WIDE.search(tail)
                return f"{w.group(2)}.{w.group(3)}" if w else tail[4]
            if m.find(b"++UE5+") >= 0:
                return "5"
    except (OSError, ValueError, IndexError):
        pass
    return ""


def ue_version(install, cache_only=False):
    """«5.4» / «4.27» / «5» (UE5 без рядка версії) / «» — з *-Shipping.exe; кеш за розміром і mtime.
    cache_only — лише з кешу (обгортка перед запуском: exe не читаємо, щоб не затримувати гру)."""
    if not install:
        return ""
    exes = glob.glob(os.path.join(install, "*", "Binaries", "Win64", "*Shipping*.exe")) + \
        glob.glob(os.path.join(install, "*", "Binaries", "WinGDK", "*Shipping*.exe"))
    cache = C.load_json(_cache_file(), {})
    for exe in exes:
        try:
            st = os.stat(exe)
        except OSError:
            continue
        key = f"{exe}:{st.st_size}:{int(st.st_mtime)}"
        if key not in cache and cache_only:
            continue
        if key not in cache:
            cache[key] = _scan_exe(exe)
            try:
                C.save_json(_cache_file(), cache)
            except OSError:
                pass
        if cache[key]:
            return cache[key]
    if glob.glob(os.path.join(install, "Engine", "Plugins", "NNE")):
        return "5"
    return ""


def _engine(install, facts_e):
    if install:
        if glob.glob(os.path.join(install, "*", "Binaries", "Win*", "*Shipping*.exe")):
            return "unreal"
        if glob.glob(os.path.join(install, "re_chunk_000.pak*")) or \
                glob.glob(os.path.join(install, "*", "re_chunk_000.pak*")):
            return "re_engine"
        if glob.glob(os.path.join(install, "UnityPlayer.dll")) or \
                glob.glob(os.path.join(install, "*_Data", "app.info")):
            return "unity"
    e = facts_e or ""
    for k, v in (("unreal", "unreal"), ("re engine", "re_engine"), ("unity", "unity")):
        if k in e:
            return v
    return re.sub(r"[^a-z0-9]+", "_", e).strip("_") or "generic"


def _tune_engine(appid):
    """Адаптер графіки гри з tune.json (generic:winreg…) — щоб область уроків була та сама в усіх модулях."""
    try:
        for k, e in (C.load_json(C.TUNE_FILE, {}) or {}).items():
            if str(k).split(":")[0] == str(appid) and isinstance(e, dict) and e.get("engine"):
                return str(e["engine"])
    except Exception:  # noqa: BLE001
        pass
    return ""


def context(appid, install=None, compat=None, adapter="", route="", mako=None, renderer="", scan_ue=True):
    """scan_ue=False — без читання exe (умови «ue» тоді не діють); "cache" — версія UE лише з кешу
    (обгортка перед запуском: не затримувати гру, а область уроків — та сама, що й після гри)."""
    f = C.game_facts(appid) or {}
    dx = [str(x) for x in (f.get("dx") or [])]
    fe = str(f.get("e") or "").lower()
    eng = _engine(install, fe)
    adapter = adapter or _tune_engine(appid)
    ue = ue_version(install, cache_only=(scan_ue == "cache")) if eng == "unreal" and scan_ue else ""
    if eng == "unreal" and not ue:
        ue = "5" if "unreal engine 5" in fe else "4" if "unreal engine 4" in fe else ""
    dx12 = any("12" in x for x in dx)
    if renderer:
        r = renderer.lower()
        api = "vk_native" if r.startswith("vulkan") else "dx12" if "12" in r else "dx11"
    else:
        api = "dx12" if dx12 else "vk_native" if f.get("vk") else ("dx11" if dx else "")
    ac = str(f.get("ac") or "")
    if not ac and install:
        try:
            import fsr_common as F
            ac = F.has_anticheat(install) or ""
        except Exception:  # noqa: BLE001
            ac = ""
    return {"appid": str(appid), "install": install or "", "compat": compat or "", "engine": eng, "ue": ue,
            "facts_e": fe, "api": api, "dx": dx, "up": str(f.get("up") or "").lower(), "ac": ac,
            "ro": bool(f.get("ro")), "adapter": adapter or "", "route": route or "", "mako": mako}


def scope_key(ctx):
    """Вузька область класового уроку: рушій + мінорна версія UE (5.4), інакше рушій / адаптер."""
    if ctx["engine"] == "unreal":
        return f"unreal:{ctx['ue'] or '?'}"
    if ctx["engine"] in ("re_engine", "unity"):
        return ctx["engine"]
    if ctx["adapter"].startswith("generic:"):
        return ctx["adapter"]
    return f"{ctx['engine']}:{ctx['api'] or '?'}"


def _listify(x):
    return x if isinstance(x, (list, tuple)) else [x]


def _ue_ok(want, have):
    """«5» — будь-яка 5.x; «5.4» — лише 5.4; «5.3+» — 5.3 і новіші. Невідома мінорна — вузьке не діє."""
    if not have:
        return False
    want = str(want)
    plus = want.endswith("+")
    w, h = want.rstrip("+").split("."), str(have).split(".")
    if w[0] != h[0]:
        return False
    if len(w) == 1:
        return True
    if len(h) == 1:
        return False
    return int(h[1]) >= int(w[1]) if plus else h[1] == w[1]


def _files(ctx, pats):
    for p in _listify(pats):
        if p.startswith("pfx:"):
            base = os.path.join(ctx["compat"], "pfx", "drive_c", "users", "steamuser") if ctx["compat"] else ""
            rel = p[4:]
        else:
            base, rel = ctx["install"], p
        if base and glob.glob(os.path.join(base, rel)):
            return True
    return False


KNOWN_WHEN = ("appid", "engine", "ue", "api", "up", "ac", "ro", "files", "adapter", "route", "mako")


def matches(when, ctx):
    for k, want in (when or {}).items():
        if k == "appid":
            ok = ctx["appid"] in {str(x) for x in _listify(want)}
        elif k == "engine":
            ok = bool(re.search(want, f"{ctx['engine']}|{ctx['facts_e']}", re.I))
        elif k == "ue":
            ok = _ue_ok(want, ctx["ue"])
        elif k == "api":
            ok = ctx["api"] in _listify(want)
        elif k == "up":
            ok = bool(re.search(want, ctx["up"], re.I))
        elif k == "ac":
            ok = bool(ctx["ac"]) == bool(want)
        elif k == "ro":
            ok = ctx["ro"] == bool(want)
        elif k == "files":
            ok = _files(ctx, want)
        elif k == "adapter":
            ok = bool(re.search(want, ctx["adapter"] or ""))
        elif k == "route":
            ok = ctx["route"] in _listify(want)
        elif k == "mako":
            ok = ctx["mako"] is not None and bool(ctx["mako"]) == bool(want)
        else:
            return False                    # невідома умова — правило не діє (тест ловить опечатки)
        if not ok:
            return False
    return True


_SCALES = None


def _scales():
    global _SCALES
    if _SCALES is None:
        try:
            import generic_settings as G
            _SCALES = [list(s) for s in G.STRING_SCALES] + [list(s) for s in G.TOGGLES]
        except Exception:  # noqa: BLE001
            _SCALES = []
    return _SCALES


def _num(x):
    try:
        return float(str(x).strip().strip('"'))
    except (TypeError, ValueError):
        return None


def _fmt_like(n, like):
    s = str(like).strip()
    if re.fullmatch(r"-?\d+", s):
        return str(int(n))
    m = re.fullmatch(r"-?\d+[.](\d+)", s)
    return f"{n:.{len(m.group(1))}f}" if m else str(n)


def _lower(v, o):
    """Менше з двох значень (числа або слова однієї шкали); None — не порівняти."""
    a, b = _num(v), _num(o)
    if a is not None and b is not None:
        return v if a <= b else _fmt_like(b, v)
    try:
        import generic_settings as G
        cv, co = G._core(v), G._core(o)
    except Exception:  # noqa: BLE001
        cv, co = str(v).lower(), str(o).lower()
    for sc in _scales():
        if cv in sc and co in sc:
            return v if sc.index(cv) <= sc.index(co) else o
    return None


def higher(v, o):
    """True — v вище за o, False — не вище, None — не порівняти (різні шкали / не числа)."""
    a, b = _num(v), _num(o)
    if a is not None and b is not None:
        return a > b
    try:
        import generic_settings as G
        cv, co = G._core(v), G._core(o)
    except Exception:  # noqa: BLE001
        cv, co = str(v).lower(), str(o).lower()
    for sc in _scales():
        if cv in sc and co in sc:
            return sc.index(cv) > sc.index(co)
    return None


# роздільність, рендер FSR, пресети — керують адаптери (NG2B: sg.ResolutionQuality=0 означає DLSS/FSR)
NOT_CLAMPED = re.compile(r"(?i)resolution|scale|ratio|render|preset")
ON_OFF = {"true": "false", "on": "off", "enabled": "disabled", "enable": "disable", "yes": "no"}


class Rules:
    def __init__(self):
        self.ids, self.notes, self.args = [], [], []
        self.cap_rt = False
        self.never_raise = []
        self.deny_cvars, self.deny_force = [], []
        self.flags = {}
        self.ctx = {}

    def _set(self, k, v):
        old = self.flags.get(k)
        if isinstance(v, str) and v in LEVEL:
            if old is None or LEVEL[v] > LEVEL.get(old, 0):
                self.flags[k] = v
        elif isinstance(v, bool):
            self.flags[k] = bool(old) or v
        elif old is None:
            self.flags[k] = v

    def add(self, rule):
        d = rule.get("do") or {}
        self.ids.append(str(rule.get("id", "?")))
        self.cap_rt = self.cap_rt or bool(d.get("cap_rt"))
        self.never_raise += [str(x) for x in _listify(d.get("never_raise") or [])]
        self.deny_cvars += [str(x) for x in _listify(d.get("deny_cvars") or [])]
        self.deny_force += [str(x) for x in _listify(d.get("deny_force_cvars") or [])]
        self.args += [a for a in _listify(d.get("args") or []) if a not in self.args]
        for k in ("ue5_tweak", "clean_picture", "unity_tweak", "intro_skip", "hlx", "mako", "hlx_route",
                  "lock", "force_ini", "keep_engine_ini_lock", "hlx_ref", "mem", "dynres"):
            if k in d:
                self._set(k, d[k])
        if rule.get("why"):
            self.notes.append(f"{rule.get('id')}: {rule['why']}")

    def flag(self, k, default=None):
        return self.flags.get(k, default)

    def _never_raise(self, k):
        if NOT_CLAMPED.search(k):
            return False
        return any(p == "*" or re.search(p, k, re.I) for p in self.never_raise)

    def clamp_ladder(self, ladder, original):
        """Трасування — завжди вимкнене; ключі never_raise — не вище оригіналу гравця.
        Однакові сусідні сходинки зливаються (кожна сходинка має щось змінювати)."""
        if not ladder:
            return ladder
        try:
            import generic_settings as G
            is_rt = G.is_rt
        except Exception:  # noqa: BLE001
            def is_rt(_k):
                return False
        out = []
        for st in ladder:
            if not isinstance(st, dict):
                out.append(st)
                continue
            st = dict(st)
            for k, v in list(st.items()):
                if v is None:
                    continue
                if self.cap_rt and is_rt(k):
                    n = _num(v)
                    if n is not None and n > 0:
                        st[k] = _fmt_like(0, v)
                    elif str(v).strip().lower() in ON_OFF:
                        st[k] = ON_OFF[str(v).strip().lower()]
                    continue
                o = (original or {}).get(k)
                if o is not None and self._never_raise(k):
                    low = _lower(v, o)
                    if low is not None:
                        st[k] = low
            if not out or out[-1] != st:
                out.append(st)
        return out

    def cvar_ok(self, key, force=False):
        pats = self.deny_cvars + (self.deny_force if force else [])
        return not any(re.search(p, key, re.I) for p in pats)

    def filter_tweaks(self, tweaks):
        return [(k, v) for k, v in tweaks if self.cvar_ok(k)]


def load_rules():
    data = C.load_json(RULES_FILE, {})
    return list(data.get("rules", []) if isinstance(data, dict) else data)


def for_game(appid, install=None, compat=None, adapter="", route="", mako=None, renderer="", ctx=None):
    ctx = ctx or context(appid, install, compat, adapter, route, mako, renderer)
    r = Rules()
    r.ctx = ctx
    for rule in load_rules():
        try:
            if matches(rule.get("when"), ctx):
                r.add(rule)
        except (re.error, TypeError, ValueError):
            continue
    return r


# ------------------------------------------------------------------ уроки, які плагін записує сам

def _lessons():
    d = C.load_json(lessons_file(), {})
    if not isinstance(d, dict):
        d = {}
    d.setdefault("games", {})
    d.setdefault("classes", {})
    return d


def allowed(appid, var, ctx=None, rules=None):
    """(можна, чому, нагляд). Порядок: урок цієї гри → класовий урок → правила розробника.
    «Увімкнути для цієї гри» (user_allow) знімає уроки, але не правила розробника з off.
    Підозри після падіння з кількома змінами повертаються по ОДНІЙ за запуск (перша в черзі retest)."""
    appid = str(appid)
    d = _lessons()
    g = d["games"].get(appid, {})
    mine = var in (g.get("user_allow") or [])
    off = (g.get("off") or {}).get(var)
    if off and not mine:
        rt = g.get("retest") or []
        if rt and rt[0] == var:
            return True, "повертаю на перевірку (по одному за запуск)", True
        return False, human_why(off.get("why", "гра падала з цим")), False
    if ctx is not None and not mine:
        cl = (d["classes"].get(scope_key(ctx)) or {}).get(var) or {}
        games = sorted(a for a in (cl.get("games") or {}) if a != appid)
        if games and time.time() - float(cl.get("t", 0)) < PROBATION_TTL:
            names = ", ".join(games)[:60]
            if len(games) >= CLASS_CONFIRM_GAMES:
                return False, f"падало в {len(games)} іграх рушія {scope_key(ctx)} ({names})", False
            if not any(not s.get("vars", {}).get(var) for s in g.get("clean") or []):
                return False, f"на пробі: падало в {names} ({scope_key(ctx)}) — спершу чистий запуск без цього", False
            return True, f"на пробі: падало в {names} ({scope_key(ctx)})", True
    if rules is not None:
        lvl = rules.flag(var, "on")
        if lvl in ("off", "risk_only"):
            return False, "правило: " + ", ".join(rules.ids)[:80], False
        if lvl == "probation":
            return True, "правило: під наглядом", True
    watch = (g.get("watch") or {}).get(var)
    if watch and not mine:
        # 0.95: двічі слабкий сигнал (зависання / обірвана сесія) з тими самими змінами — нагляд, не вимкнення.
        # Перевіряється останнім: класові уроки й правила суворіші (рев'ю 0.95)
        return True, human_why(watch.get("why", "на пробі: гра зависала з цим")), True
    return True, "", False


def record_session(appid, ctx, active, signals, build=""):
    """Після гри — див. _record_session. 1.0: під замком lessons.json (цикл подій, потоки плагіна й обгортка)."""
    with C.json_lock(lessons_file()):
        return _record_session(appid, ctx, active, signals, build)


def _record_session(appid, ctx, active, signals, build=""):
    """Після гри. active — {var: значення} втручань цієї сесії; signals — сигнали падіння
    ("uecc", "coredump", "fast_exit" — сильні; "abnormal_end", "rc", "hang", "fast_exit0" — слабкі).
    Повертає текст тосту або ""."""
    appid = str(appid)
    d = _lessons()
    g = d["games"].setdefault(appid, {})
    act = {k: v for k, v in (active or {}).items() if k in VARS and v}
    now = int(time.time())
    if build and g.get("build") and g["build"] != build:
        # гру оновлено: непідтверджені підозри перевіряються знову
        g["off"] = {k: v for k, v in (g.get("off") or {}).items() if v.get("state") == "confirmed"}
        g["retest"] = [v for v in (g.get("retest") or []) if v in g["off"]]
    if build:
        g["build"] = build
    expire_suspects(g, now)
    strong = [s for s in (signals or []) if s in STRONG]
    rt = list(g.get("retest") or [])
    # «зависла» / швидкий вихід з кодом 0 — надто слабко, щоб назвати винуватцем пункт на повторній перевірці
    rt_hit = bool(rt and rt[0] in act) and not set(signals or []) <= NO_CONFIRM
    if not signals:
        g["clean"] = ((g.get("clean") or []) + [{"t": now, "vars": act}])[-5:]
        if g.get("watch"):                            # чистий запуск з пунктом на нагляді — нагляд знято
            g["watch"] = {k: v for k, v in g["watch"].items() if k not in act}
        if rt and rt[0] in act:                       # повернутий пункт пройшов чистий запуск
            (g.get("off") or {}).pop(rt[0], None)
            g["retest"] = rt[1:]
        elif rt:
            # повернутий пункт у цьому запуску не ввімкнувся (графіку не підвищували, MAKO вимкнув гравець) —
            # інакше черга застрягла б і решта (FSR 4, MAKO) лишилась би вимкненою назавжди
            if rt[0] == "graphics_up":
                (g.get("off") or {}).pop(rt[0], None)  # «не підвищувати» перевірити не можна — знімаємо
                g["retest"] = rt[1:]
            else:
                g["retest"] = rt[1:] + rt[:1]         # у кінець черги, наступним — інший
        C.save_json(lessons_file(), d)
        return ""
    clean = g.get("clean") or []
    last = clean[-1].get("vars", {}) if clean else None
    suspects = [v for v in act if last is None or last.get(v) != act[v]]
    # гравець сам дозволив (user_allow), а гра знову впала — дозвіл знято, урок діє знову
    ua = [v for v in (g.get("user_allow") or []) if v not in suspects]
    if g.get("user_allow") and len(ua) != len(g["user_allow"]):
        g["user_allow"] = ua
    prev_crash = (g.get("crash") or [{}])[-1]
    g["crash"] = ((g.get("crash") or []) + [{"t": now, "sig": list(signals), "vars": act, "sus": suspects}])[-10:]
    offd = g.setdefault("off", {})
    msg = ""
    same = bool(suspects) and sorted(prev_crash.get("sus") or []) == sorted(suspects)
    # 0.95: «повтор» — лише якщо серед цих двох падінь є хоч один сильний сигнал. Два слабкі (зависання через
    # відеопам'ять R&C 19.12, обірвана сесія) самі MAKO / FSR 4 не вимикають — лише нагляд (watch)
    prev_strong = any(s in STRONG for s in (prev_crash.get("sig") or []))
    repeat = same and prev_strong
    if not strong and not rt_hit and not repeat:
        # слабкий сигнал (зависання / перезавантаження, код виходу) діє лише з повтором — той самий набір
        # підозр у попередньому падінні — або для пункту, що повертається на перевірку (0.92: R&C 19.12 —
        # причиною було трасування, а не MAKO / FSR 4)
        if same:
            w = g.setdefault("watch", {})
            for v in suspects:
                w[v] = {"t": now, "why": f"на пробі: гра двічі не завершилась нормально з цим ({sig_words(signals)})",
                        "sig": list(signals)}
        C.save_json(lessons_file(), d)
        return ""
    if rt_hit:
        culprit = rt[0]                               # упала саме після повернення — винуватця знайдено
        offd[culprit] = {"t": now, "state": "confirmed", "why": f"гра впала після повернення ({sig_words(signals)})",
                         "sig": list(signals)}
        g["retest"] = rt[1:]
        _class_add(d, ctx, culprit, appid, strong)
        msg = f"знайдено причину падіння: {culprit} — для цієї гри вимкнено"
    elif not suspects:
        msg = ""                                      # усе як у чистому запуску — не через нас
    elif len(suspects) == 1:
        v = suspects[0]
        prev = offd.get(v) or {}
        state = "confirmed" if (prev.get("state") in ("suspect", "confirmed") and strong) else "suspect"
        offd[v] = {"t": now, "state": state, "why": f"гра впала з цим ({sig_words(signals)})", "sig": list(signals)}
        if strong:
            _class_add(d, ctx, v, appid, strong)
        msg = f"гра впала після «{v}» — для неї вимкнено"
    else:
        for v in suspects:
            offd.setdefault(v, {"t": now, "state": "bisect", "why": "гра впала, причина серед кількох змін"})
        new = [v for v in RETEST_ORDER if v in suspects]
        # 0.96: об'єднати з наявною чергою (там можуть бути прострочені підозри — expire_suspects), не перезаписати
        g["retest"] = new + [v for v in rt if v not in new and v in offd]
        msg = "гра впала після кількох змін — вимкнув усі, повертатиму по одній за запуск: " + ", ".join(new)
    C.save_json(lessons_file(), d)
    return msg


SIGNAL_WORDS = {"uecc": "звіт про падіння Unreal", "coredump": "гра впала", "fast_exit": "закрилась одразу після запуску",
                "fast_exit0": "закрилась одразу після запуску", "abnormal_end": "сесія обірвалась", "hang": "зависла",
                "rc": "завершилась з помилкою"}
_SIG_PAREN = re.compile(r"\(([a-z_0-9]+(?:\s*,\s*[a-z_0-9]+)*)\)")


def sig_words(signals):
    """0.96.1: коди сигналів падіння → людські слова для меню (сирі коди лишаються в полі sig для логіки)."""
    out = []
    for s in signals or []:
        w = SIGNAL_WORDS.get(str(s), str(s))
        if w not in out:
            out.append(w)
    return ", ".join(out)


def human_why(why):
    """Старі записи (до 0.96.1) мають коди в дужках — «гра впала з цим (uecc, coredump)» → людськими словами."""
    def rep(m):
        codes = [c.strip() for c in m.group(1).split(",")]
        if not all(c in SIGNAL_WORDS for c in codes):
            return m.group(0)
        return f"({sig_words(codes)})"
    return _SIG_PAREN.sub(rep, str(why or ""))


def expire_suspects(g, now=None):
    """0.96: підозри гри з терміном. «suspect» (одне падіння, не підтверджене) старше SUSPECT_TTL — у кінець черги
    retest (повернеться на перевірку по одному за запуск, як після падіння з кількома змінами); нагляд (watch)
    старше SUSPECT_TTL — знято. Підтверджені (confirmed) лишаються до зміни збірки гри. Запис без часу (до 0.96) —
    «датований зараз». Повертає список пунктів, поставлених на перевірку."""
    now = int(now if now is not None else time.time())
    off = g.get("off") or {}
    rt = list(g.get("retest") or [])
    back = []
    for v, o in off.items():
        if not isinstance(o, dict):
            continue
        if not o.get("t"):
            o["t"] = now
            continue
        if o.get("state") == "suspect" and v not in rt and now - float(o["t"]) >= SUSPECT_TTL:
            o["retest_t"] = now
            rt.append(v)
            back.append(v)
    if back:
        g["retest"] = rt
    w = g.get("watch")
    if isinstance(w, dict):
        for v, o in list(w.items()):
            if isinstance(o, dict) and not o.get("t"):
                o["t"] = now
            elif isinstance(o, dict) and now - float(o.get("t") or now) >= SUSPECT_TTL:
                w.pop(v, None)
    return back


def next_retest(appid):
    """Що повернути в ЦЬОМУ запуску (лише одне): перший у черзі; решта підозр лишаються вимкненими."""
    g = _lessons()["games"].get(str(appid), {})
    rt = g.get("retest") or []
    return rt[0] if rt else ""


def _class_add(d, ctx, var, appid, strong):
    if ctx is None or not strong:
        return
    cl = d["classes"].setdefault(scope_key(ctx), {}).setdefault(var, {"games": {}, "t": 0})
    cl["games"][str(appid)] = int(cl["games"].get(str(appid), 0)) + 1
    cl["t"] = int(time.time())


def user_allow(appid, var, on=True):
    """Кнопка «Увімкнути для цієї гри» — гравець бере ризик на себе."""
    with C.json_lock(lessons_file()):
        _user_allow(appid, var, on)


def _user_allow(appid, var, on=True):
    d = _lessons()
    g = d["games"].setdefault(str(appid), {})
    ua = set(g.get("user_allow") or [])
    if on:
        ua.add(var)
    else:
        ua.discard(var)
    g["user_allow"] = sorted(ua)
    if on:
        # гравець бере ризик на себе: підозра знята й з черги повернень
        (g.get("off") or {}).pop(var, None)
        (g.get("watch") or {}).pop(var, None)
        g["retest"] = [v for v in (g.get("retest") or []) if v != var]
    C.save_json(lessons_file(), d)


LABELS = {"ue5_tweak": "UE5 твік", "clean_picture": "Чиста картинка", "intro_skip": "Пропуск заставок",
          "hlx": "FSR 4 Lite", "ll": "Обмежувач OptiScaler", "mako": "Генерація кадрів MAKO",
          "force_ini": "Графіка через Engine.ini", "graphics_up": "Підвищення графіки"}


def lessons_for(appid, ctx=None):
    """Для меню: що вимкнено для гри уроками (падіння) — [{var, label, why, state}]."""
    appid = str(appid)
    g = _lessons()["games"].get(appid, {})
    out = []
    for var, o in sorted((g.get("off") or {}).items()):
        if var in (g.get("user_allow") or []):
            continue
        out.append({"var": var, "label": LABELS.get(var, var), "why": human_why(o.get("why") or ""),
                    "state": str(o.get("state") or "suspect")})
    if ctx is not None:
        for var in VARS:
            if any(x["var"] == var for x in out):
                continue
            ok, why, _w = allowed(appid, var, ctx)
            if not ok and why:
                out.append({"var": var, "label": LABELS.get(var, var), "why": why, "state": "class"})
    return out


def rules_ok():
    """Правила розробника завантажились (інакше модулі беруть старі вшиті списки)."""
    try:
        return bool(load_rules())
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ втручання цього запуску

def _session_file():
    return os.path.join(C.CACHE_DIR, "session_vars.json")


def mark(appid, var, value=1, session=None):
    """Модуль обгортки (autotune / ue_tweaks / intro / hlx) записує, що він увімкнув у ЦЬОМУ запуску —
    після гри плагін знає, з чим саме гра впала (атрибуція уроків)."""
    session = session or os.environ.get("AUTOFPS_SESSION") or ""
    if not session or var not in VARS:
        return
    try:
        d = C.load_json(_session_file(), {})
        if not isinstance(d, dict) or d.get("session") != session:
            d = {"session": session, "appid": str(appid), "vars": {}}
        if value:
            d["vars"][var] = value
        else:
            d["vars"].pop(var, None)
        C.save_json(_session_file(), d)
    except (OSError, ValueError, TypeError):
        pass


def session_vars(session):
    d = C.load_json(_session_file(), {})
    if isinstance(d, dict) and session and d.get("session") == session:
        return dict(d.get("vars") or {})
    return {}


# ------------------------------------------------------------------ CLI для обгортки

def _launch(appid, mako, args):
    install = os.environ.get("AUTOFPS_INSTALL") or os.environ.get("STEAM_COMPAT_INSTALL_PATH") or None
    if not install:
        for a in args:
            m = re.search(r"(.*/steamapps/common/[^/]+)", a)
            if m and os.path.isdir(m.group(1)):
                install = m.group(1)
                break
    compat = os.environ.get("AUTOFPS_COMPAT") or os.environ.get("STEAM_COMPAT_DATA_PATH") or ""
    ctx = context(appid, install, compat, mako=mako, scan_ue="cache")
    r = for_game(appid, ctx=ctx)
    if mako:
        ok, why, _watch = allowed(appid, "mako", ctx, r)
        if not ok:
            print(f"MAKO=off {why}")
    for a in r.args:
        if a not in args:
            print(f"ARG={a}")
    if r.flag("dynres"):
        print("NOTE=гра має власну динамічну роздільність — заміри FPS приблизні")


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "launch":
        try:
            _launch(sys.argv[2], len(sys.argv) > 3 and sys.argv[3] == "1", sys.argv[4:])
        except Exception as e:  # noqa: BLE001 — гра запускається за будь-яких умов
            print(f"ERR={e!r}", file=sys.stderr)
        return 0
    if len(sys.argv) >= 3 and sys.argv[1] == "show":
        r = for_game(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
        print(json.dumps({"ctx": r.ctx, "rules": r.ids, "flags": r.flags}, ensure_ascii=False, indent=1))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
