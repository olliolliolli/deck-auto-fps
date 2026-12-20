"""Радник AutoFPS: після гри дивиться, на що пішла енергія, і пропонує те, що реально заощадить.

Чиста логіка (без sysfs і без файлів) — дані збирає main.py (energy.py), тут лише рахунок.
Правило: порада лише там, де ефект видно з замірів цієї гри; сам по собі ліміт FPS
не радимо (заміряно: 48→40 при тому самому профілі = −0,3 Вт — частоту тримає профіль)."""
import math
import time

MIN_SESSION_S = 600         # від батареї ≥10 хв…
MIN_CLEAN_S = 300           # …з них ≥5 хв «чистої гри»
MIN_BIN_S = 60              # профіль живлення рахуємо, якщо на ньому ≥60 с
VRM_LOSS = 1.1              # втрати перетворювачів (оцінка)
SPL_GUESS = {"low-power": 8, "balanced": 15, "performance": 23}    # Legion Go S, SteamOS 3.9 (оцінка)
STEP_GAIN = 1.09            # одна сходинка графіки ≈ +9 % FPS, поки замірів мало
MARGIN = 1.04
REPEAT_S = 14 * 86400       # ту саму пораду (той самий підпис) — не частіше ніж раз на 14 днів
TOAST_GAP_S = 86400         # тост — не частіше одного на гру на добу
SAMPLE_S = 5
RENDER50_MAX_FRAC = 0.55    # гра вже рендерить не більше стількох виходу — порада «рендер 50 %» не має сенсу
FG_LIGHT_GPU = 20           # 1.0: з MAKO ×2 GPU зайнятий менше (медіана сесії) — генерація кадрів не потрібна


MEM_ENGINES = ("unreal", "swarm", "generic")   # рушії, де AutoFPS сам знижує текстури (як у main.py)


def _med(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def _r(x, n=1):
    return None if x is None else round(x, n)


class SessAgg:
    """Зразки сесії (раз на ~5 с у чистих вікнах) → підсумок по профілях живлення."""

    FIELDS = ("sys", "soc", "gfx", "cpu", "misc", "rest", "fps", "gpu", "br")

    def __init__(self, appid, t0=None):
        self.appid = str(appid)
        self.t0 = t0 or time.time()
        self.bins = {}
        self.n_bat = self.n_ac = self.n_ac_dis = 0
        self.thr = {"power": 0, "hot": 0}
        self.mako = []
        self.prev = None
        self.bl_pairs = []
        self.charge = []

    def add(self, s, now=None):
        """s: prof, ac, dis, sys, soc, gfx, cpu, misc, rest, fps, gpu, br, throttle, charge_w."""
        now = now or time.time()
        if s.get("ac"):
            self.n_ac += 1
            if s.get("dis"):
                self.n_ac_dis += 1          # на зарядці, а батарея все одно сідає
            if s.get("charge_w") is not None:
                self.charge.append(s["charge_w"])
            self.prev = None
            return
        self.n_bat += 1
        b = self.bins.setdefault(s.get("prof") or "?", {k: [] for k in self.FIELDS})
        for k in self.FIELDS:
            b[k].append(s.get(k))
        if s.get("throttle") in self.thr:
            self.thr[s["throttle"]] += 1
        p = self.prev
        # яскравість змінив гравець, а APU не змінився — різниця «решти» = екран
        if p and now - p["t"] <= 3 * SAMPLE_S and p.get("br") is not None and s.get("br") is not None \
                and abs(s["br"] - p["br"]) >= 10 and None not in (s.get("soc"), p.get("soc"), s.get("rest"), p.get("rest")) \
                and abs(s["soc"] - p["soc"]) < 1.0:
            self.bl_pairs.append([round(s["br"] - p["br"], 1), round(s["rest"] - p["rest"], 2)])
        self.prev = dict(s, t=now)

    def add_mako(self, share):
        if share is not None and 0 <= share <= 1:
            self.mako.append(share)

    def finalize(self, info, now=None):
        """info: base, mult, mode, tune{level,steps,bound,user_level,mem_drop,engine,converged},
        hlx{route,ratio}, mako{mult,perf}, mem{...}, tv, ac_start."""
        now = now or time.time()
        prof = {}
        for k, b in self.bins.items():
            n = len(b["fps"])
            if n * SAMPLE_S < MIN_BIN_S:
                continue
            row = {"s": n * SAMPLE_S}
            for f in self.FIELDS:
                v = _avg(b[f]) if f != "fps" else _med(b[f])
                row[f] = _r(v, 2 if f in ("sys", "soc", "gfx", "cpu", "misc", "rest") else 1)
            prof[k] = row
        return {
            "v": 1, "appid": self.appid, "t0": int(self.t0), "dur": int(now - self.t0),
            "bat_s": self.n_bat * SAMPLE_S, "ac_s": self.n_ac * SAMPLE_S,
            "ac_dis_s": self.n_ac_dis * SAMPLE_S, "charge_w": _r(_med(self.charge)),
            "thr": {k: v * SAMPLE_S for k, v in self.thr.items()},
            "mako_share": _r(_med(self.mako), 3), "bl_pairs": self.bl_pairs[-10:],
            "prof": prof, **info,
        }


def main_prof(rec):
    """Профіль, на якому пройшла більша частина сесії від батареї."""
    p = rec.get("prof") or {}
    if not p:
        return None, None
    k = max(p, key=lambda x: p[x]["s"])
    return k, p[k]


def learn_backlight(model, pairs):
    """Нахил «Вт на 1 % яскравості» — медіана ≥3 пар (лише з того, що гравець змінював сам)."""
    model = dict(model or {})
    allp = (model.get("pairs") or []) + [p for p in pairs or [] if p[0]]
    allp = allp[-30:]
    model["pairs"] = allp
    k = [d_w / d_br for d_br, d_w in allp if d_br]
    k = [x for x in k if 0 < x < 0.2]                 # 0–20 Вт на всю шкалу — правдоподібно
    model["b"] = round(_med(k), 4) if len(k) >= 3 else None
    return model


def _prof_name(key):
    try:
        return key.split(":")[1]
    except (AttributeError, IndexError):
        return None


def battery_minutes(wh_full, w):
    return int(wh_full / w * 60) if wh_full and w and w > 1 else None


def predict_watts(rec_row, prof_key, ctx, tdp_w=None):
    """Скільки споживатиме система на іншому профілі: замір цієї гри, інакше SPL × втрати."""
    if tdp_w and tdp_w.get(prof_key):
        return float(tdp_w[prof_key]), True
    name = _prof_name(prof_key)
    spl = (ctx.get("spl") or {}).get(name) or SPL_GUESS.get(name)
    if not spl or rec_row.get("sys") is None or rec_row.get("soc") is None:
        return None, False
    soc_new = min(rec_row["soc"], float(spl))
    return rec_row["sys"] - (rec_row["soc"] - soc_new) * VRM_LOSS, False


def steps_needed(fps_need, fps_have, hist):
    """Скільки сходинок графіки треба, щоб з fps_have стало fps_need (з замірів цієї гри)."""
    if not fps_have or fps_have >= fps_need:
        return 0
    g = gain(hist)
    return int(math.ceil(math.log(fps_need / fps_have) / math.log(g)))


def gain(hist):
    pts = {}
    for h in hist or []:
        pts.setdefault(int(h["level"]), []).append(float(h["p10"]))
    if len(pts) < 2:
        return STEP_GAIN
    xs = sorted(pts)
    ys = [math.log(max(1.0, sum(pts[x]) / len(pts[x]))) for x in xs]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx if sxx else math.log(STEP_GAIN)
    return min(1.25, max(1.03, math.exp(b)))


def _item(id_, title, body, sig, gain_w=None, gain_min=None, action=None, toast=True, prio=0):
    return {"id": id_, "title": title, "body": body, "sig": sig, "gain_w": _r(gain_w),
            "gain_min": gain_min, "action": action, "toast": toast, "prio": prio}


def advise(rec, ctx):
    """rec — підсумок сесії (SessAgg.finalize), ctx — стан гри:
    levels (ключі профілів від найтихішого), tdp (збережене), tdp_w, tdp_fps, spl, wh_full,
    tune (запис підбору графіки), model (яскравість), pd_w, eco (пробний економ)."""
    out = []
    ok_bat = rec.get("bat_s", 0) >= MIN_SESSION_S and \
        sum(p["s"] for p in (rec.get("prof") or {}).values()) >= MIN_CLEAN_S and not rec.get("tv")
    key, row = main_prof(rec)
    tune = ctx.get("tune") or {}
    wh_full = ctx.get("wh_full")
    base = int(rec.get("base") or 0)
    gpu_bound = (tune.get("bound") or "gpu") != "cpu" and not tune.get("ineffective")

    # 1. Графіка трохи нижче + тихіший профіль — єдине, що реально знижує вати
    levels = ctx.get("levels") or []
    eco = ctx.get("eco") or {}
    if ok_bat and row and key in levels and levels.index(key) > 0 and gpu_bound and base \
            and tune.get("converged") and not tune.get("user_override") and not eco \
            and row.get("sys") and row.get("soc"):
        lower = None
        for k in reversed(levels[:levels.index(key)]):
            if _prof_name(k) != _prof_name(key):      # той самий профіль без турбо — майже без різниці у Вт
                lower = k
                break
        if lower:
            w_new, measured = predict_watts(row, lower, ctx, ctx.get("tdp_w"))
            fps_low = (ctx.get("tdp_fps") or {}).get(lower)
            if fps_low is None and row.get("soc") and row.get("fps"):
                spl = (ctx.get("spl") or {}).get(_prof_name(lower)) or SPL_GUESS.get(_prof_name(lower))
                if spl:   # FPS GPU-гри ≈ ∝ потужності^0.6 (оцінка; уточниться пробою)
                    fps_low = row["fps"] * (min(1.0, spl / row["soc"]) ** 0.6)
            steps_max = int(tune.get("steps") or 12) - 1 - int(tune.get("level") or 0)
            n = steps_needed(base * MARGIN, fps_low, tune.get("history")) if fps_low else None
            if w_new is not None and n is not None and 0 < n <= min(4, steps_max):
                dw = row["sys"] - w_new
                dm = (battery_minutes(wh_full, w_new) or 0) - (battery_minutes(wh_full, row["sys"]) or 0)
                if dw >= 3 or dm >= 20:
                    est = "" if measured else "≈"
                    out.append(_item(
                        "eco_graphics", f"Економ: {est}+{dm} хв від батареї",
                        f"Зараз {row['sys']:.0f} Вт (APU {row['soc']:.0f} Вт). Графіка на {n} "
                        f"сход{'инку' if n == 1 else 'инки'} нижче дозволить тихіший профіль живлення: "
                        f"{est}{w_new:.0f} Вт, {base} FPS ті самі. Спробую в наступній грі; не сподобається — «Як було»",
                        f"{key}>{lower}:{n}:{round(dw)}", gain_w=dw, gain_min=dm,
                        action={"kind": "eco_trial", "steps": n, "from": key, "to": lower, "base_w": row["sys"], "base_soc": row["soc"],
                                "base": base, "label": "Спробувати"}, prio=dm or dw * 5))

    # 2. Підкачка: текстури на рівень нижче
    mem = rec.get("mem") or {}
    grew = (mem.get("swap_med") or 0) - (mem.get("swap_min") or 0)
    if (grew >= 2.0 or mem.get("spikes_mem", 0) >= 5) and not int(tune.get("mem_drop") or 0):
        # 0.95.1: AutoFPS сам знижує текстури в усіх іграх, де веде графіку (Unreal, Swarm, загальний адаптер:
        # R&C — реєстр). Без кнопки дії порада мала дві однакові кнопки відмови
        ours = str(tune.get("engine") or "").startswith(MEM_ENGINES)
        out.append(_item(
            "textures", "Текстури на рівень нижче",
            f"Гра тримала +{grew:.1f} ГБ у підкачці, ривків через пам'ять: {mem.get('spikes_mem', 0)}. "
            + ("Натисни — AutoFPS знизить лише текстури з наступного запуску" if ours
               else "Знизь у меню гри якість текстур на рівень — ривки зникнуть"),
            f"mem:{round(grew)}:{mem.get('spikes_mem', 0) // 5}",
            action={"kind": "mem_drop", "label": "Знизити текстури"} if ours else None, prio=40))

    # 3. Рендер 50 % (FSR 4 Lite через OptiScaler) — коли GPU у стелі, а графіку вже знижено
    hlx = rec.get("hlx") or {}
    # 0.96.1: гра вже рендерить ≤ 55 % виходу (власний апскейлер на «продуктивності» — R&C: 720x456 з 1440x904) —
    # «рендер 50 %» нічого не дасть; фактичний масштаб — з OptiScaler.log (render_frac)
    rf = hlx.get("render_frac")
    low_render = rf is not None and float(rf) <= RENDER50_MAX_FRAC
    if hlx.get("route") == "scaler" and not hlx.get("ratio") and gpu_bound and row \
            and tune.get("engine") != "opti_ratio" and not low_render \
            and (row.get("gpu") or 0) >= 90:
        out.append(_item(
            "render50", "FSR 4: рендер 50 %",
            f"GPU завантажений на {row['gpu']:.0f} %. Рендер 50 % (FSR 4 Lite відновить чіткість) "
            "дає запас FPS — тоді AutoFPS зможе взяти тихіший профіль. Перевір картинку в наступній грі",
            "render50", action={"kind": "render50", "label": "Увімкнути 50 %"}, prio=15))

    # 4. MAKO: частка генерації кадрів у роботі GPU
    mk = rec.get("mako") or {}
    share = rec.get("mako_share")
    gl = rec.get("gpu_load_med")
    light = int(mk.get("mult") or 0) >= 2 and gl is not None and gl < FG_LIGHT_GPU and base > 0
    fga = ctx.get("fg_auto")
    if light and fga == "off":
        # 0.99.1: генерацію вже вимкнув AutoFPS (main.py → _fg_auto_decide) — показуємо, що зроблено (тост уже був)
        out.append(_item(
            "fg_off_done", "Генерацію кадрів вимкнено",
            f"Гра і так тягне 60 FPS на низькому живленні (GPU зайнятий лише на ~{gl:.0f} %) — AutoFPS вимкнув "
            "генерацію кадрів MAKO для неї з наступного запуску: рівніші кадри й менша затримка. "
            "Повернути — вкладка MAKO",
            "fg_off_done", toast=False, prio=12))
    elif light and fga not in ("user", "need"):
        # 1.0: гра дуже легка (War in the North: GPU 1–8 % з MAKO ×2) — генерація тут лише додає затримку й
        # артефакти. 0.99.1: автоматичне рішення ще не прийняте (замало чистої гри) — кнопка; гравець сам повернув
        # генерацію (user) або без неї гра не тримала ціль (need) — не радимо
        out.append(_item(
            "fg_light", "Генерація кадрів тут не потрібна",
            f"У цій грі генерація кадрів не потрібна: гра і так тягне 60–80 FPS на низькому живленні "
            f"(GPU зайнятий лише на ~{gl:.0f} %). Натисни — AutoFPS вимкне генерацію кадрів MAKO для неї з "
            "наступного запуску (повернути — вкладка MAKO)",
            f"fg_light:{round(gl / 10)}", action={"kind": "fg_off", "label": "Вимкнути генерацію зараз"}, prio=12))
    elif not light and share is not None and share >= 0.15 and not mk.get("perf") and gpu_bound:
        out.append(_item(
            "mako_cost", f"MAKO забирає ≈{share * 100:.0f} % роботи GPU",
            "Вкладка MAKO → «Режим продуктивності»: легша модель генерації, менше навантаження. "
            "Множник і FPS ті самі",
            f"mako:{round(share * 20)}", toast=False, prio=10))

    # 5. Яскравість
    model = ctx.get("model") or {}
    br = row.get("br") if row else None
    if ok_bat and br is not None and br >= 60:
        b = model.get("b")
        if b and b * (br - 40) >= 1.0:
            w = b * (br - 40)
            out.append(_item("brightness", f"Яскравість {br:.0f} % → 40 %: −{w:.1f} Вт",
                             "Швидке меню Steam → яскравість. Екран — друге найбільше споживання після APU",
                             f"br:{round(br / 10)}", gain_w=w, toast=False, prio=w * 5))
        elif br >= 75 and not b:
            out.append(_item("brightness", f"Яскравість {br:.0f} %",
                             "Екран — друге найбільше споживання після APU. Знизиш у швидкому меню Steam — "
                             "AutoFPS заміряє, скільки це дає", f"br:{round(br / 10)}", toast=False, prio=1))

    # 6. Зарядка: лише факт узгодженої потужності (без «повільна зарядка» щоразу)
    pd_w = ctx.get("pd_w")
    if rec.get("ac_s", 0) >= 300 and pd_w and pd_w < 60 and rec.get("ac_dis_s", 0) >= 60:
        out.append(_item("charger", f"Зарядка узгодила лише {pd_w:.0f} Вт",
                         "Під час гри батарея сідала навіть на зарядці. Для 65 Вт потрібні блок 65 Вт+ "
                         "і кабель USB-C 5 А (з e-marker); через хаб / док потужність менша",
                         f"pd:{round(pd_w)}", toast=False, prio=5))

    out.sort(key=lambda x: -(x["prio"] or 0))
    return out


def eco_result(rec, eco, wh_full):
    """Пробний економ відіграно: скільки заощадило. None — ще замало даних."""
    key, row = main_prof(rec)
    if rec.get("bat_s", 0) < MIN_SESSION_S or not row or row.get("sys") is None:
        return None
    w0 = eco.get("base_w")
    if not w0:
        return None
    soc0 = eco.get("base_soc")
    # за APU (×втрати VRM), а не за всією системою: яскравість екрана не змішується з ефектом економу
    dw = (soc0 - row["soc"]) * VRM_LOSS if soc0 and row.get("soc") is not None else w0 - row["sys"]
    dm = (battery_minutes(wh_full, w0 - dw) or 0) - (battery_minutes(wh_full, w0) or 0)
    same_fps = int(rec.get("base") or 0) >= int(eco.get("base") or 0)     # нижчий ліміт — не заслуга економу
    return {"prof": key, "w": row["sys"], "dw": round(dw, 1), "dm": dm, "fps": row.get("fps"),
            "worth": dw >= 1.5 and same_fps}


def visible(items, state, now=None):
    """Відфільтрувати відкладені й приховані (приховане повертається, якщо змінився підпис)."""
    now = now or time.time()
    out = []
    for it in items:
        st = state.get(it["id"]) or {}
        if st.get("never") and st.get("sig") == it["sig"]:
            continue
        if st.get("until", 0) > now:
            continue
        out.append(it)
    return out


def pick_toast(items, state, now=None):
    """Не більше одного тосту на гру на добу; ту саму пораду — лише при новому підписі або за 14 днів."""
    now = now or time.time()
    if now - state.get("_toast_t", 0) < TOAST_GAP_S:
        return None
    for it in items:
        if not it.get("toast"):
            continue
        st = state.get(it["id"]) or {}
        if st.get("toast_sig") == it["sig"] and now - st.get("toast_t", 0) < REPEAT_S:
            continue
        return it
    return None
