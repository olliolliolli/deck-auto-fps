"""1.0.5 «економія енергії»: по тесту на кожен пункт.
№1 статистика кандидатів живлення (вати APU / системи, чисті секунди, утримання ліміту, 1% low, ривки, незалежні
   перевірки, умови), сумісність зі старими tdp_apu.
№2 найдешевший ДОВЕДЕНИЙ профіль: ≥ 2 незалежні перевірки, виграш ≥ 1,5 Вт APU, плавність не гірша; коротка проба з
   негайним поверненням і паузою між пробами.
№3 турбо CPU: прив'язане до умов, користь на додатковий ват; дозвіл турбо тихого режиму — теж за умовами.
№4 пояснення — у журналі й на картці «Остання гра»."""
import unittest
from unittest import mock

import _home  # noqa: E402  тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
import test_096 as T  # noqa: E402  заглушка decky, main

main, C = T.main, T.C
P = main.P

LEVELS = [{"profile": "low-power", "boost": False}, {"profile": "balanced", "boost": False},
          {"profile": "balanced", "boost": True}, {"profile": "performance", "boost": False},
          {"profile": "performance", "boost": True}]
PERF_N, PERF_B, BAL_B = "p:performance:n", "p:performance:b", "p:balanced:b"


def pw():
    x = P.PowerCtl.__new__(P.PowerCtl)
    x.levels, x.kind, x.available, x.boost_ok, x.error = [dict(lv) for lv in LEVELS], "profiles", True, True, ""
    return x


def plugin(idx=4):
    p = main.Plugin.__new__(main.Plugin)
    p._reset_game_state()
    p.appid, p.games, p.settings = "7", {}, dict(main.DEFAULT_SETTINGS)
    p.device = {"id": "legion_go_s", "max_hz": 120, "res": [1920, 1200], "quality_target": 40, "tiers": [30, 40, 60]}
    p.pw, p.ac, p.base, p.mult, p.sfg = pw(), False, 40, 1, 0
    p.tdp_key, p.tdp_cur, p.tdp_last, p.phase, p.tune_level = "legion_go_s:bat:40", idx, 0.0, "locked", 1
    p.tdp_state, p.tdp_samples, p.sess_tdp_key, p.tdp_floor = "settled", [], None, -1
    p._quiet = lambda: "off"
    p._vrr = lambda: False
    p._save_games = p._save_games_bg = lambda: None
    p._apu_watts = lambda: 13.2
    p._battery_now = lambda: (20.0, 40.0, True, 80)
    p._smooth = lambda since=0.0, span=None, now=None: {"secs": 90, "low1": 38.0, "low1_raw": 38.0,
                                                        "stutters_min": 0.4, "avg": 40.0}
    p.sets = []
    p._tdp_set = lambda i, why="": (p.sets.append((i, why)), setattr(p, "tdp_cur", i))
    return p


def windows(p, n, fps=40.0, gpu=85.0, t0=1000.0):
    with mock.patch.object(main.Plugin, "_perf_window", lambda self, now, span=12.0: (True, fps, gpu)):
        for i in range(n):
            p._pv_tick(t0 + i * p.PV_WIN_S)


def stats(p):
    return p.games["7"]["pw_stats"][p._pv_key()]


class Stats(unittest.TestCase):
    def test_check_recorded_with_conditions(self):
        p = plugin(3)
        windows(p, 6)                                                # 72 с чистої гри
        with mock.patch.object(C, "smooth_verdict", lambda *a, **k: "good"):
            self.assertTrue(p._pv_close())
        key = p._pv_key()
        self.assertEqual(key, "legion_go_s:bat:40|g1|rnative|m1")    # пристрій, джерело, ліміт + графіка, роздільність, MAKO
        r = stats(p)[PERF_N]
        self.assertEqual((r["apu"], r["sys"], r["s"], r["held"], r["low1"], r["stut"], r["ok"]),
                         (13.2, 20.0, 72, 1.0, 38.0, 0.4, 1))
        windows(p, 6, t0=2000.0)                                     # та сама сесія — не незалежна перевірка
        with mock.patch.object(C, "smooth_verdict", lambda *a, **k: "good"):
            p._pv_close()
        self.assertEqual(stats(p)[PERF_N]["ok"], 1)

    def test_menu_freeze_heat_not_counted(self):
        p = plugin(3)
        windows(p, 6, gpu=2.0)                                       # меню (War in the North: GPU 0–3 %)
        self.assertIsNone(getattr(p, "pv", None))
        p.hung = True
        windows(p, 6, t0=3000.0)
        self.assertIsNone(getattr(p, "pv", None))
        p.hung, p.hot = False, True
        windows(p, 6, t0=4000.0)
        self.assertIsNone(getattr(p, "pv", None))

    def test_short_or_not_held_check(self):
        p = plugin(3)
        windows(p, 3)                                                # 36 с — замало для перевірки
        self.assertIsNone(p._pv_close())
        windows(p, 6, fps=33.0, t0=2000.0)                           # не тримає ліміт 40
        with mock.patch.object(C, "smooth_verdict", lambda *a, **k: "good"):
            self.assertFalse(p._pv_close())
        self.assertEqual(stats(p)[PERF_N]["bad"], 1)

    def test_old_tdp_apu_compatible(self):
        p = plugin(4)
        p.games["7"] = {"tdp_apu": {"legion_go_s:bat:40": {PERF_B: 31.9}}}
        self.assertEqual(p._pv_apu(PERF_B), 31.9)


def proven(p, key, apu, ok=2, held=0.95, low1=38.0, stut=0.4):
    p._pv_table(create=True)[key] = {"apu": apu, "ok": ok, "last_ok": True, "held": held, "low1": low1, "stut": stut,
                                     "s": 300}


class CheapestProven(unittest.TestCase):
    def test_witn_turbo_off(self):
        """War in the North: «Продуктивний» без турбо 13,2 Вт проти 31,9 з турбо при тих самих 60 FPS — вимикаємо."""
        p = plugin(4)
        proven(p, PERF_B, 31.9)
        proven(p, PERF_N, 13.2)
        self.assertEqual(p._pv_best(4), (3, 18.7))

    def test_needs_two_checks_gain_and_smoothness(self):
        p = plugin(4)
        proven(p, PERF_B, 34.9)
        proven(p, PERF_N, 31.8, ok=1)                                # одна перевірка — ще не доведено
        self.assertIsNone(p._pv_best(4))
        proven(p, PERF_N, 34.0)                                      # виграш 0,9 Вт < 1,5
        self.assertIsNone(p._pv_best(4))
        proven(p, PERF_N, 31.8, low1=30.0)                           # 1% low гірший
        self.assertIsNone(p._pv_best(4))
        proven(p, PERF_N, 31.8, stut=3.0)                            # ривків більше
        self.assertIsNone(p._pv_best(4))
        proven(p, PERF_N, 31.8)
        self.assertEqual(p._pv_best(4), (3, 3.1))

    def test_begin_switches_to_proven(self):
        p = plugin(None)
        p.games["7"] = {"tdp": {"legion_go_s:bat:40": PERF_B}}
        proven(p, PERF_B, 31.9)
        proven(p, PERF_N, 13.2)
        p.tdp_orig, p.thermal_owned, p.tuning, p.power_user = {}, False, False, False
        p._tdp_wanted = lambda: "auto"
        p._qgame = lambda: p.games["7"]
        p._tdp_begin()
        self.assertEqual(p.sets[-1][0], 3)
        self.assertEqual(p.games["7"]["tdp"]["legion_go_s:bat:40"], PERF_B)     # рев'ю H4: базове — не перезаписано
        self.assertEqual(p.games["7"]["pw_pick"][p._pv_key()], PERF_N)          # вибір — за повним ключем умов
        self.assertIn("Турбо CPU вимкнено", p.pv_note)
        self.assertIn("18.7 Вт", p.pv_note)


class Trial(unittest.TestCase):
    def setup(self):
        p = plugin(4)
        p.games["7"] = {"tdp": {"legion_go_s:bat:40": PERF_B}}
        proven(p, PERF_B, 34.9)
        p._pv_table(create=True)[PERF_N] = {"apu": 31.8, "ok": 1, "last_ok": True, "held": 0.95, "s": 120}
        return p

    def tick(self, p, n, fps, t0=1000.0):
        """Справжня послідовність _tdp_tick (контроль проби — у статистиці вікон, рев'ю: не прямий виклик порятунку)."""
        p._thermal_tick = lambda now: None
        p.tdp_check_t = 10 ** 12
        with mock.patch.object(main.Plugin, "_perf_window", lambda self, now, span=12.0: (True, fps, 85.0)):
            for i in range(n):
                p._tdp_tick(t0 + i * p.PV_WIN_S)

    def test_trial_then_immediate_return_and_pause(self):
        p = self.setup()
        self.assertTrue(p._pv_trial_start(4))
        self.assertEqual(p.sets[-1][0], 3)                           # проба дешевшого
        with mock.patch.object(C, "smooth_verdict", lambda *a, **k: "good"):
            self.tick(p, 6, 30.0)                                    # стійкий дефіцит — одразу назад
        self.assertEqual(p.sets[-1][0], 4)
        self.assertIsNone(p.pv_trial)
        self.assertEqual(p.games["7"]["tdp"]["legion_go_s:bat:40"], PERF_B)   # збережене не змінено
        self.assertEqual(stats(p)[PERF_N]["trial"]["n"], 2)          # наступна проба — рідше
        p2 = self.setup()
        p2.games["7"]["pw_stats"] = p.games["7"]["pw_stats"]
        self.assertIsNone(p2._pv_trial_cand(4))                      # пауза між пробами

    def test_trial_success_second_check_switches(self):
        p = self.setup()
        self.assertTrue(p._pv_trial_start(4))
        windows(p, 6)
        with mock.patch.object(C, "smooth_verdict", lambda *a, **k: "good"):
            self.assertTrue(p._pv_close())
        self.assertEqual(p.games["7"]["pw_pick"][p._pv_key()], PERF_N)   # 2-га незалежна перевірка — доведено
        self.assertEqual(p.games["7"]["tdp"]["legion_go_s:bat:40"], PERF_B)
        self.assertIn("Турбо CPU вимкнено", p.pv_note)

    def test_steady_37_5_of_40_returns(self):
        """Рев'ю H1: стабільні 37,5 при ліміті 40 — не «просідання» для порятунку (> 93 %), але проба невдала."""
        p = self.setup()
        self.assertTrue(p._pv_trial_start(4))
        with mock.patch.object(C, "smooth_verdict", lambda *a, **k: "good"):
            self.tick(p, 6, 37.5)
        self.assertEqual(p.sets[-1][0], 4)                           # за 45–60 с чистої гри — назад
        self.assertIsNone(p.pv_trial)
        self.assertEqual(stats(p)[PERF_N]["bad"], 1)
        self.assertFalse(stats(p)[PERF_N]["last_ok"])

    def test_target_lost_after_good_start(self):
        """Рев'ю H6: перші 4 вікна 40/40 (старт проби вдалий), далі стабільні 37,5 — контроль триває всю пробу."""
        p = self.setup()
        self.assertTrue(p._pv_trial_start(4))
        with mock.patch.object(C, "smooth_verdict", lambda *a, **k: "good"):
            self.tick(p, 4, 40.0)
            self.assertIsNotNone(p.pv_trial)                         # старт вдалий
            self.tick(p, 3, 37.5, t0=2000.0)
        self.assertIsNone(p.pv_trial)
        self.assertEqual(p.sets[-1][0], 4)

    def test_single_stray_window_tolerated(self):
        p = self.setup()
        self.assertTrue(p._pv_trial_start(4))
        with mock.patch.object(C, "smooth_verdict", lambda *a, **k: "good"):
            self.tick(p, 8, 40.0)
            self.tick(p, 1, 37.0, t0=2000.0)                         # одна важка сцена з 8 вікон
            self.tick(p, 3, 40.0, t0=3000.0)
        self.assertIsNotNone(p.pv_trial)
        self.assertEqual(p.sets[-1][0], 3)

    def test_overheat_cancels_without_raising_power(self):
        """Рев'ю H2: перегрів під час проби — пробу скасовано, живлення не підвищуємо, кандидату не вирок."""
        p = self.setup()
        self.assertTrue(p._pv_trial_start(4))
        p.hot = True
        self.tick(p, 3, 30.0)
        self.assertIsNone(p.pv_trial)
        self.assertEqual(p.sets[-1][0], 3)                           # не повернуто на потужніший
        self.assertNotIn("bad", stats(p)[PERF_N])
        p2 = self.setup()
        self.assertTrue(p2._pv_trial_start(4))
        p2.thermal_owned = True
        self.assertFalse(p2._tdp_rescue())
        self.assertEqual(p2.sets[-1][0], 3)

    def test_limit_change_mid_trial(self):
        """Рев'ю H3: ліміт FPS змінився посеред проби — повернення на стару «from» не відбувається."""
        p = self.setup()
        self.assertTrue(p._pv_trial_start(4))
        p.tdp_key = "legion_go_s:bat:30"                            # новий ліміт — інші умови
        self.assertFalse(p._tdp_rescue())
        self.assertIsNone(p.pv_trial)
        self.assertEqual(p.sets[-1][0], 3)
        p2 = self.setup()
        self.assertTrue(p2._pv_trial_start(4))
        p2.tdp_orig, p2.thermal_owned, p2.tuning, p2.power_user = {}, False, False, False
        p2._tdp_wanted = lambda: "off"
        p2._tdp_restore = lambda: None
        p2._tdp_begin()                                              # керування заново — проба скасована
        self.assertIsNone(p2.pv_trial)

    def test_trial_waits_for_clean_baseline(self):
        """Рев'ю M1: на старті — спершу чисте вікно на збереженому, лише тоді проба."""
        p = self.setup()
        p.tdp_cur = None
        p.tdp_orig, p.thermal_owned, p.tuning, p.power_user = {}, False, False, False
        p._tdp_wanted = lambda: "auto"
        p._qgame = lambda: p.games["7"]
        p._tdp_begin()
        self.assertEqual(p.sets[-1][0], 4)
        self.assertIsNone(p.pv_trial)
        windows(p, 2)
        self.assertEqual(p.sets[-1][0], 3)                           # базовий замір є — проба

    def test_one_probe_per_session(self):
        p = self.setup()
        p.sess_probe = True
        self.assertFalse(p._pv_trial_start(4))


class Boost(unittest.TestCase):
    D = staticmethod(main.Plugin._boost_decide)

    def ab(self, on_avg, off_avg, on_w, off_w, on_p5=30.0, off_p5=30.0, cond="c", target=40):
        return {"on": [{"avg": on_avg, "p5": on_p5, "apu": on_w, "cond": cond, "target": target}] * 2,
                "off": [{"avg": off_avg, "p5": off_p5, "apu": off_w, "cond": cond, "target": target}] * 2}

    def test_off_that_misses_target_never_wins(self):
        """Рев'ю H7: ON 40 / P5 35 / 25 Вт проти OFF 37,5 / P5 34 / 15 Вт — OFF не тримає ціль 40, тож турбо лишається."""
        self.assertEqual(self.D(self.ab(40.0, 37.5, 25.0, 15.0, on_p5=35.0, off_p5=34.0), "c"), "on")

    def test_both_miss_target_no_efficiency_off(self):
        """Рев'ю-3 H7: ON 38,7 / P5 33 / 25 Вт проти OFF 34 / P5 32 / 15 Вт — обидва нижче 97 % цілі 40; ефективність
        на ват не порівнюємо (вимкнути турбо = −4,7 FPS), турбо лишається."""
        self.assertEqual(self.D(self.ab(38.7, 34.0, 25.0, 15.0, on_p5=33.0, off_p5=32.0), "c"), "on")
        # обидва не тримають, але без турбо не гірше — вимикаємо, як і раніше
        self.assertEqual(self.D(self.ab(36.0, 35.9, 25.0, 15.0, on_p5=30.0, off_p5=30.0), "c"), "off")

    def test_watts_without_benefit_off(self):
        self.assertEqual(self.D(self.ab(40.8, 39.0, 25.0, 21.0), "c"), "off")    # +4 Вт за +1,8 FPS (< 0,5 FPS/Вт)…
        self.assertEqual(self.D(self.ab(40.5, 39.0, 25.0, 21.0), "c"), "off")    # +4 Вт за +1,5 FPS — без користі

    def test_real_benefit_on(self):
        self.assertEqual(self.D(self.ab(45.0, 39.0, 25.0, 21.0), "c"), "on")     # +6 FPS / 4 Вт
        self.assertEqual(self.D(self.ab(40.5, 39.0, 25.0, 21.0, on_p5=34.0), "c"), "on")   # просідання кращі

    def test_conditions_bound(self):
        self.assertIsNone(self.D(self.ab(45.0, 39.0, 25.0, 21.0, cond="інші"), "c"))
        p = plugin(None)
        p.settings["boost_ab"] = True
        p.games["7"] = {"boost": {"on": [], "off": [], "pick": "on", "pick_cond": "bat:40:1|g5|rnative|m1"}}
        p._tune_entry = lambda a=None: {"bound": "gpu"}
        p._tdp_wanted = lambda: "off"
        p._out_fps = lambda: 40
        p.power_user = False
        p.pw.tdp = object()
        p._run_io = lambda fn: None
        p._boost_begin()
        self.assertNotIn("pick", p.games["7"]["boost"])              # графіка інша (g1) — не підтверджено

    def test_quiet_turbo_only_same_conditions(self):
        p = plugin(None)
        p._quiet = lambda: "quiet"
        p.games["7"] = {"quiet_turbo": True, "quiet_turbo_cond": "g5|rnative|m1"}
        p._qgame = lambda: p.games["7"]
        p.game_bound, p.quiet_turbo, p.power_user, p.thermal_owned, p.tuning = None, False, False, False, False
        p._tdp_wanted = lambda: "off"
        p._quiet_hold_only = lambda: None
        p._tdp_begin()
        self.assertFalse(p.quiet_turbo)                              # умови інші — дозвіл не діє
        p.games["7"]["quiet_turbo_cond"] = p._quiet_turbo_key()
        p._tdp_begin()
        self.assertTrue(p.quiet_turbo)
        p.games["7"]["quiet_turbo_cond"] = "інший ліміт"
        p._tdp_begin()
        self.assertFalse(p.quiet_turbo)                              # рев'ю M7: щоразу заново


class ConditionsChange(unittest.TestCase):
    def test_900p_proven_not_used_native(self):
        """Рев'ю H4: доведений на 900p дешевший профіль не діє на рідній роздільності (свої перевірки)."""
        p = plugin(4)
        p.quiet_res_on = True
        proven(p, PERF_B, 31.9)
        proven(p, PERF_N, 13.2)
        self.assertEqual(p._pv_best(4), (3, 18.7))
        p.quiet_res_on = False
        self.assertIsNone(p._pv_best(4))
        self.assertNotIn("tdp", p.games["7"])


class BoostFourLaunches(unittest.TestCase):
    """Рев'ю H5: чотири послідовні реальні запуски A/B турбо — оцінки з тими самими умовами, далі вибір."""
    def launch(self, p, avg):
        p.base, p.mult, p.boost_mode, p.boost_tried = 0, 1, "full", False   # старт гри: ліміту ще немає
        p._boost_maybe()
        self.assertIsNone(getattr(p, "boost_variant", None))         # з base=0 — не починаємо
        p.base = 40                                                  # ліміт встановлено (_lock)
        p._boost_maybe()
        var = p.boost_variant
        p.sess_win = [(avg[var], 30.0, None)] * 30
        p._boost_end()
        return var

    def test_learns(self):
        p = plugin(None)
        p.settings["boost_ab"] = True
        p.games["7"] = {}
        p._tune_entry = lambda a=None: {"bound": "gpu"}
        p._tdp_wanted = lambda: "off"
        p._out_fps = lambda: 40
        p.power_user, p.telemetry, p.sess = False, {}, None
        p.pw.tdp = object()
        p._run_io = lambda fn: None
        p._notify = lambda *a, **k: None
        seen = [self.launch(p, {"on": 40.0, "off": 39.9}) for _ in range(4)]
        self.assertEqual(sorted(seen), ["off", "off", "on", "on"])
        ab = p.games["7"]["boost"]
        self.assertEqual(ab.get("pick"), "off")
        self.assertEqual(ab.get("pick_cond"), p._boost_cond())

    def test_conditions_changed_mid_session_discarded(self):
        p = plugin(None)
        p.settings["boost_ab"] = True
        p.games["7"] = {}
        p._tune_entry = lambda a=None: {"bound": "gpu"}
        p._tdp_wanted = lambda: "off"
        p._out_fps = lambda: 40
        p.power_user, p.telemetry, p.sess = False, {}, None
        p.pw.tdp = object()
        p._run_io = lambda fn: None
        p.base, p.boost_mode, p.boost_tried = 40, "full", False
        p._boost_maybe()
        p.tune_level = 5                                             # умови змінились посеред сесії
        p.sess_win = [(40.0, 30.0, None)] * 30
        p._boost_end()
        ab = p.games["7"]["boost"]
        self.assertEqual(ab["on"] + ab["off"], [])


class BoostManualMode(unittest.TestCase):
    """Рев'ю H8: ручний ліміт — оцінка A/B турбо з вікон _manual_meas (не з порожнього sess_win); без даних — не «off»."""
    def test_manual_windows_score_recorded(self):
        p = plugin(None)
        p.settings = dict(main.DEFAULT_SETTINGS, boost_ab=True, quality_target="40")
        p.games["7"] = {}
        p._tune_entry = lambda a=None: {"bound": "gpu"}
        p._tdp_wanted = lambda: "off"
        p._out_fps = lambda: 40
        p.power_user, p.telemetry, p.sess = False, {}, None
        p.pw.tdp = object()
        p._run_io = lambda fn: None
        p._just_resumed = lambda now: False
        p._qgame = lambda: None
        p.phase, p.base, p.boost_mode, p.boost_tried, p.sess_win = "manual", 40, "full", False, []
        p._boost_maybe()
        self.assertEqual(p.boost_variant, "on")                      # без даних — першим «з турбо», не вимкнене
        t = 100.0
        for _ in range(31):                                          # 31 вікно по 10 с ручного режиму
            p.samples = [(t + i, 40.0, 90.0) for i in range(11)]
            p._manual_meas(t + 10.5)
            t += 11.0
        self.assertEqual(p.sess_win, [])                             # «Авто»-статистика рівня не зачеплена
        p._boost_end()
        ab = p.games["7"]["boost"]
        self.assertEqual(len(ab["on"]), 1)
        self.assertEqual((ab["on"][0]["avg"], ab["on"][0]["target"]), (40.0, 40))


class Explain(unittest.TestCase):
    def test_card_and_journal(self):
        p = plugin(3)
        p.mem_next, p.arb, p.pv_note = False, None, "Турбо CPU вимкнено: без нього ліміт тримається, а APU споживає на 3.1 Вт менше"
        p._gtt = lambda: None
        with self.assertLogs(main.decky.logger.name, "INFO") as lg:
            sm = p._last_game_sum({"fps_avg": 40.0, "target": 40, "held_pct": 96})
        self.assertEqual(sm["power"], p.pv_note)
        self.assertIn("Турбо CPU вимкнено", " ".join(lg.output))
        p.pv_note, p.boost_note = None, "Турбо CPU вимкнено для цієї гри: +4.0 Вт APU, а FPS 40 проти 39 без нього"
        self.assertIn("+4.0 Вт", p._last_game_sum({"fps_avg": 40.0, "target": 40})["power"])


if __name__ == "__main__":
    unittest.main()
