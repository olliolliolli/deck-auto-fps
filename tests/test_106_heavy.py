"""1.0.6 «важкі UE5 та AAA»: по тесту на кожен пункт — через справжні шляхи коду.
№1 причина ривка в момент ривка (LogReader → _spike_tick): пам'ять / спад частоти GPU / упор у потужність / підвантаження /
   невідомо; _rough_excuse не пояснює пізніших ривків старим піком GTT; домінантна причина — на картці.
№2 пропуск слабкої проміжної сходинки (autotune.decide) лише за суворих умов і з відкатом; умови пише _record_tune.
№3 адаптивна нижча ціль (лише з дозволу гравця): _manual_meas → _low_tick, підтвердження, гістерезис, варіанти.
№4 історія GTT (_gtt_tick), дія mem_drop за часом до 90 %, «далі знижувати марно»."""
import time
import unittest
from unittest import mock

import _home  # noqa: E402  тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
import test_096 as T  # noqa: E402  заглушка decky, main, тимчасові файли (Base)

main, C, AT = T.main, T.C, T.AT
KEY, APP = T.KEY, T.APP
COLS = "fps,frametime,cpu_load,gpu_load,cpu_temp,gpu_core_clock,ram_used,swap_used"


def quiet(*_a, **_k):
    return None


def reader():
    r = main.LogReader()
    r.cols = {c: i for i, c in enumerate(COLS.split(","))}
    return r


def row(r, ft, gpu=95, clk=2000, swap=1.0, n=0):
    r._row([str(round(1000 / ft, 1)), str(ft), "50", str(gpu), "60", str(clk), str(4 + n * 0.001), str(swap)], [])


def plugin():
    p = main.Plugin.__new__(main.Plugin)
    p._reset_game_state()
    p.reader = reader()
    p.appid, p.base, p.sfg = APP, 40, 0
    p.gtt_frac, p.energy_last, p.gpu_hw = 0.5, {}, []
    return p


def play(p, now, spike_ft=80, spike_gpu=95, spike_clk=2000, spike_swap=1.0):
    for i in range(20):                                          # жива гра 40 FPS
        row(p.reader, 25.0, n=i)
    row(p.reader, spike_ft, gpu=spike_gpu, clk=spike_clk, swap=spike_swap, n=99)
    p._spike_tick(now)


class SpikeCause(unittest.TestCase):
    def last(self, p):
        return p.spike_log[-1][1]

    def test_memory_swap_growing(self):
        p = plugin()
        play(p, 1000.0, spike_swap=1.3)                          # підкачка росте саме зараз
        self.assertEqual(self.last(p), "mem")

    def test_gpu_clock_drop(self):
        p = plugin()
        p.gpu_hw = [(990.0 + i, 2000.0, 3000.0, 95.0) for i in range(8)]
        play(p, 1000.0, spike_clk=1500)
        self.assertEqual(self.last(p), "clock")

    def test_power_limit(self):
        p = plugin()
        p.energy_last = {"throttle": "power", "t": 995.0}
        play(p, 1000.0)
        self.assertEqual(self.last(p), "power")

    def test_loading_and_unknown(self):
        p = plugin()
        play(p, 1000.0, spike_gpu=30)
        self.assertEqual(self.last(p), "load")
        play(p, 1001.0)
        self.assertEqual(self.last(p), "unknown")              # доказів немає — невідомо
        self.assertEqual(p.spike_cls, {"load": 1, "unknown": 1})

    def test_old_gtt_peak_does_not_excuse_later_spikes(self):
        p = plugin()
        p.gtt_peak, p.gtt_frac = 0.95, 0.50                      # пік був давно, зараз 50 %
        p._spike_tick(time.time())                               # кільцевий буфер: GTT зараз
        p.spike_log = [(time.time() - 20, "unknown")] * 8
        st = {"avg": 35.0, "low1": 27.0, "events": 0, "events_mem": 0}
        self.assertIsNone(p._rough_excuse(st, 40, 37))           # раніше — «пам'ять (GTT 95%)»
        p.gtt_frac = 0.91
        p.ctx_ring = []
        p._spike_tick(time.time())
        self.assertIn("GTT 91%", p._rough_excuse(st, 40, 37))

    def test_dominant_cause_on_card(self):
        p = plugin()
        p.gpu_hw = [(990.0 + i, 2000.0, 3000.0, 95.0) for i in range(8)]
        for i in range(6):
            play(p, 1000.0 + i, spike_clk=1500)
        play(p, 1010.0)
        p.mem_next, p.arb = False, None
        p._gtt = lambda: None
        sm = p._last_game_sum({"fps_avg": 38.0, "target": 40})
        self.assertEqual(sm["spikes"], "Ривки (7): переважно спад частоти GPU — 6 з 7")
        p2 = plugin()
        play(p2, 1000.0)
        p2._gtt, p2.mem_next, p2.arb = (lambda: None), False, None
        self.assertIsNone(p2._last_game_sum({"fps_avg": 38.0})["spikes"])   # 1 ривок — без висновку


# ------------------------------------------------------------------ №2 пропуск слабкої сходинки

LADDER = [{"sg.PostProcessQuality": "3", "sg.GlobalIlluminationQuality": "3", "sg.ReflectionQuality": "3"},
          {"sg.PostProcessQuality": "2", "sg.GlobalIlluminationQuality": "3", "sg.ReflectionQuality": "3"},
          {"sg.PostProcessQuality": "2", "sg.GlobalIlluminationQuality": "1", "sg.ReflectionQuality": "1"},
          {"sg.PostProcessQuality": "1", "sg.GlobalIlluminationQuality": "0", "sg.ReflectionQuality": "0"}]


def skip_entry(**last):
    # прогноз запасу ≈39 (за ним — лише наступна сходинка), а виміряно 30 (дефіцит 25 %, як Romeo: 45 проти 36,8)
    lst = dict({"level": 0, "p10": 39.0, "capped": False, "target": 40, "src": "m1", "m": 30.0, "held": 0.0,
                "cs": 300, "gpu": 96, "pw_top": True, "gtt": 0.5, "hot": False, "res_chg": False}, **last)
    return {"level": 0, "history": [], "bound": "gpu", "ladder_vals": AT.pack_ladder(LADDER), "last": lst}


class SkipWeakStep(unittest.TestCase):
    def test_skip_never_lands_on_lower_resolution(self):
        """Рев'ю-2 H9: 0 → 1 лише PostProcess, але 2 — нижча роздільність: спеціальний стрибок туди не йде."""
        e = skip_entry()
        e["ladder_vals"] = AT.pack_ladder([
            {"sg.PostProcessQuality": "3", "sg.ResolutionQuality": "100"},
            {"sg.PostProcessQuality": "2", "sg.ResolutionQuality": "100"},
            {"sg.PostProcessQuality": "2", "sg.ResolutionQuality": "85"},
            {"sg.PostProcessQuality": "1", "sg.ResolutionQuality": "70"}])
        self.assertEqual(AT.decide(e, 40, 4)[0], 1)
        self.assertNotIn("skip_from", e)

    def test_predicted_multi_step_stops_before_resolution(self):
        """Прогноз хоче одразу 3, а на 2 знижується роздільність — зупинка перед нею (далі — покроково, за заміром)."""
        lad = [{"sg.ShadowQuality": "3", "sg.ResolutionQuality": "100"},
               {"sg.ShadowQuality": "2", "sg.ResolutionQuality": "100"},
               {"sg.ShadowQuality": "1", "sg.ResolutionQuality": "85"},
               {"sg.ShadowQuality": "0", "sg.ResolutionQuality": "70"}]
        self.assertEqual(AT.cap_render_jump(lad, 0, 3), 1)
        self.assertEqual(AT.cap_render_jump(lad, 1, 3), 2)       # сама наступна сходинка — звичайний крок
        e = {"level": 0, "history": [], "ladder_vals": AT.pack_ladder(lad),
             "last": {"level": 0, "p10": 20.0, "capped": False, "target": 40}}   # старий формат: прогноз → 3
        self.assertEqual(AT.decide(e, 40, 4)[0], 1)

    def test_jump_guard_uses_current_ladder_after_remap(self):
        """Рев'ю-3 H9: драбина змінилась (стара — 3 сходинки, нова — 4) — захист стрибка дивиться на драбину ЦЬОГО запуску,
        а не на збережену стару (раніше за різної довжини захист пропускався і стрибок міг знизити роздільність)."""
        new = [{"sg.ShadowQuality": "3", "sg.ResolutionQuality": "100"},
               {"sg.ShadowQuality": "2", "sg.ResolutionQuality": "100"},
               {"sg.ShadowQuality": "1", "sg.ResolutionQuality": "85"},
               {"sg.ShadowQuality": "0", "sg.ResolutionQuality": "70"}]
        old = [{"sg.ShadowQuality": "3"}, {"sg.ShadowQuality": "1"}, {"sg.ShadowQuality": "0"}]
        mk = lambda: {"level": 0, "history": [], "ladder_vals": AT.pack_ladder(old),
                      "last": {"level": 0, "p10": 20.0, "capped": False, "target": 40}}   # прогноз → 3
        self.assertEqual(AT.decide(mk(), 40, 4, ladder=new)[0], 1)    # зупинка перед зміною роздільності
        self.assertEqual(AT.decide(mk(), 40, 4)[0], 1)                # склад невідомий (довжина інша) — без стрибка

    def test_render_scale_never_weak(self):
        """Рев'ю H4: роздільність / масштаб рендеру / режим апскейлера — не «слабка» сходинка, навіть одним ключем."""
        self.assertFalse(AT.step_weak([{"ratio": "1.50"}, {"ratio": "1.70"}, {"ratio": "2.00"}], 0))
        self.assertFalse(AT.step_weak([{"sg.ResolutionQuality": "67"}, {"sg.ResolutionQuality": "59"}], 0))
        self.assertFalse(AT.step_weak([{"scale": "80"}, {"scale": "70"}], 0))
        self.assertFalse(AT.step_weak([{"sg.ShadowQuality": "3"}, {"sg.ShadowQuality": "2"}], 0))
        self.assertFalse(AT.step_weak([{"sg.PostProcessQuality": "3"}, {"sg.PostProcessQuality": "1"}], 0))
        self.assertTrue(AT.step_weak([{"sg.PostProcessQuality": "3"}, {"sg.PostProcessQuality": "2"}], 0))
        self.assertTrue(AT.step_weak([{"a": "1"}, {"a": "1"}], 0))      # рівноцінні
        e = skip_entry()
        e["ladder_vals"] = AT.pack_ladder([{"ratio": "1.50"}, {"ratio": "1.70"}, {"ratio": "2.00"}, {"ratio": "3.00"}])
        self.assertEqual(AT.decide(e, 40, 4)[0], 1)


    def test_romeo_postprocess_only_step_skipped(self):
        e = skip_entry()
        lvl, note = AT.decide(e, 40, 4)
        self.assertEqual(lvl, 2)                                 # 0 → 1 лише PostProcess — одразу 2
        self.assertEqual(e["skip_from"]["from"], 0)
        self.assertIn("майже не легша", note)

    def test_strict_conditions(self):
        for bad in ({"pw_top": False}, {"pw_top": None}, {"gtt": 0.9}, {"hot": True}, {"res_chg": True},
                    {"lim": True}, {"m": 36.0}, {"cs": 60}):
            e = skip_entry(**bad)
            e.pop("bound") if "gpu" in bad else None
            lvl, _ = AT.decide(e, 40, 4)
            self.assertLessEqual(lvl, 1, bad)
        e = skip_entry(gpu=70)
        self.assertEqual(AT.decide(e, 40, 4)[0], 1)              # старий bound=gpu, а GPU зараз 70 % — ні
        e = skip_entry()
        e["last"].pop("gtt")
        self.assertEqual(AT.decide(e, 40, 4)[0], 1)              # GTT не заміряно — ні
        e = skip_entry(m=34.0)
        self.assertEqual(AT.decide(e, 40, 4)[0], 1)              # рівно 15 % — ще не «понад 15 %»

    def test_strong_step_not_skipped(self):
        e = skip_entry(level=1)
        e["level"] = 1                                           # 1 → 2: GI і відображення — справжня сходинка
        self.assertEqual(AT.decide(e, 40, 4)[0], 2)
        self.assertNotIn("skip_from", e)

    def test_rollback_when_jump_did_not_help(self):
        e = skip_entry()
        AT.decide(e, 40, 4)
        e["last"] = {"level": 2, "p10": 31.0, "capped": False, "target": 40, "src": "m1", "m": 30.5, "held": 0.0,
                     "cs": 300}
        lvl, note = AT.decide(e, 40, 4)
        self.assertEqual(lvl, 0)                                 # графіка тут не допомагає — назад
        self.assertTrue(e["converged"] and e["no_skip"])
        self.assertIn("не додав FPS", note)

    def test_jump_helped_keeps_going(self):
        e = skip_entry()
        AT.decide(e, 40, 4)
        e["last"] = {"level": 2, "p10": 40.0, "capped": False, "target": 40, "src": "m1", "m": 39.5, "held": 0.9,
                     "cs": 300}
        lvl, _ = AT.decide(e, 40, 4)
        self.assertGreaterEqual(lvl, 2)
        self.assertNotIn("skip_from", e)


class SkipConditionsRecorded(T.Base):
    def test_record_tune_writes_conditions(self):
        p = self.plugin()
        p.tuning, p.tdp_state, p.quiet_next = True, "max", "res"
        p.pw = mock.Mock(available=True, key=lambda i: "p:performance:n")
        p.tdp_cur = 4
        p._tdp_top = lambda: 4
        p.ctx_ring = [{"t": time.time(), "gtt": 0.62, "psi": None, "pwr": False}]
        self.put({"applied_level": 1, "level": 1, "steps": 4, "engine": "unreal", "history": []})
        p._record_tune(36.0)
        last = self.tune()[KEY]["last"]
        self.assertEqual((last["pw_top"], last["gtt"], last["hot"], last["res_chg"]), (True, 0.62, False, True))


# ------------------------------------------------------------------ №3 адаптивна нижча ціль

class LowTarget(unittest.TestCase):
    def plugin(self, floor=35):
        p = plugin()
        p.settings = dict(main.DEFAULT_SETTINGS, quality_target="40")
        p.device = {"id": "legion_go_s", "max_hz": 120, "vrr_range": [48, 120], "quality_target": 40,
                    "tiers": [30, 40, 60]}
        g = {"limit_bat": "40"}
        if floor:
            g["low"] = {"bat:40": {"floor": floor}}
        p.games = {APP: g}
        p.ac, p.phase, p.tdp_state, p.tuning, p.hot, p.hung = False, "manual", "off", False, False, False
        p._just_resumed = lambda now: False
        p._vrr = lambda: False
        p._qgame = lambda: None
        p._tune_entry = lambda a=None: {"applied_level": 3, "steps": 4, "converged": True}
        p._smooth = lambda since=0.0, span=None, now=None: {"secs": 120, "avg": 36.0, "low1": 33.0, "stutters_min": 0.2}
        p._save_games_bg = quiet
        return p

    def cfg(self, p, key="bat:40"):
        return p.games[APP]["low"][key]

    def play(self, p, fps, n=15, t0=1000.0, gpu=95.0, verdict="good"):
        """Ручна гілка _tick: ліміт з _low_base, вікна _manual_meas, рішення _low_tick. fps — число або візерунок."""
        t = t0
        pat = fps if isinstance(fps, (list, tuple)) else [fps]
        with mock.patch.object(C, "smooth_verdict", lambda *a, **k: verdict), \
                mock.patch.object(main.time, "time", lambda: t):
            for k in range(n):
                p.base = p._low_base(40)
                p.samples = [(t + i, pat[k % len(pat)], gpu) for i in range(11)]
                p._manual_meas(t + 10.5)
                p._low_tick(t + 10.5, 40)
                t += 11.0
        return t

    def test_steps_down_then_confirms_good_only(self):
        p = self.plugin()
        t = self.play(p, 36.5)                                   # 40 стійко не тримається
        self.assertEqual(p.low_trial["to"], 36)
        t = self.play(p, 36.0, t0=t, verdict="mid")              # «mid» — ще не підтвердження
        self.assertNotIn("base", self.cfg(p))
        self.play(p, 36.0, t0=t)
        self.assertEqual(self.cfg(p)["base"], 36)               # «good» — запам'ятав
        self.assertIn("Ліміт 36 замість 40", p.low_note)

    def test_trial_bad_smoothness_reverts(self):
        p = self.plugin()
        t = self.play(p, 36.5)
        self.play(p, 36.0, t0=t, verdict="bad")
        self.assertIsNone(p.low_trial)
        self.assertNotIn("base", self.cfg(p))

    def test_revoke_during_trial(self):
        """Рев'ю H1: «Ні» посеред проби — одразу ліміт гравця; підняття межі вище за пробу — теж."""
        import asyncio
        p = self.plugin(floor=30)
        self.play(p, 30.5)
        self.assertEqual(p.low_trial["to"], 36)
        self.assertTrue(asyncio.run(p.set_game_low_floor(APP, None)))
        self.assertIsNone(p.low_trial)
        self.assertEqual(p._low_base(40), 40)
        p2 = self.plugin(floor=30)
        p2.low_trial = {"key": "bat:40", "to": 32, "from": 35, "t0": 0.0}
        self.assertTrue(asyncio.run(p2.set_game_low_floor(APP, 35)))
        self.assertEqual(p2._low_base(40), 40)

    def test_other_limit_or_power_source(self):
        """Рев'ю H2: нижча ціль для 40 від батареї не діє від зарядки з 60 і після зміни ліміту гри."""
        import asyncio
        p = self.plugin()
        self.cfg(p)["base"] = 36
        self.assertEqual(p._low_base(40), 36)
        p.ac = True
        self.assertEqual(p._low_base(60), 60)                    # від зарядки — свій ліміт без дозволу
        p.ac = False
        self.assertTrue(asyncio.run(p.set_game_limit(APP, False, "45")))
        self.assertNotIn("bat:40", p.games[APP].get("low", {}))
        self.assertEqual(p._low_base(45), 45)

    def test_tuning_uses_player_limit(self):
        """Рев'ю H5: під час підбору графіки — ліміт гравця (заміри щодо нормальної цілі, без «упору у власний ліміт»)."""
        p = self.plugin()
        self.cfg(p)["base"] = 36
        p.tuning = True
        self.assertEqual(p._low_base(40), 40)
        p.tuning = False
        self.assertEqual(p._low_base(40), 36)

    def test_without_permission_unchanged(self):
        p = self.plugin(floor=None)
        self.play(p, 30.0)
        self.assertIsNone(p.low_trial)
        self.assertEqual(p._low_base(40), 40)

    def test_not_before_corrections_exhausted(self):
        p = self.plugin()
        p._tune_entry = lambda a=None: {"applied_level": 1, "steps": 4}   # графіку ще підбирають
        self.play(p, 30.0)
        self.assertIsNone(p.low_trial)
        p2 = self.plugin()
        p2.tdp_state, p2.tdp_cur, p2._tdp_top = "max", 2, (lambda: 4)      # «max», але сходинка не на стелі
        self.play(p2, 30.0)
        self.assertIsNone(p2.low_trial)

    def test_floor_respected(self):
        p = self.plugin(floor=36)
        t = self.play(p, 30.0)
        self.assertEqual(p.low_trial["to"], 36)
        self.play(p, 30.0, t0=t)                                 # і 36 не тримається — нижче межі не йде
        self.assertEqual(p.low_trial["to"], 36)

    def test_control_probe_returns_up(self):
        """Рев'ю H3: повернення — контрольною пробою ліміту гравця (60 → 36 теж можливе, без межі оцінки ×1,4)."""
        p = self.plugin()
        self.cfg(p).update(base=36, up={"t": 0, "s": -10, "n": 1})
        self.assertEqual(p._low_base(40), 40)                    # пора — сесія з лімітом гравця
        self.play(p, 40.0)
        self.assertNotIn("base", self.cfg(p))
        self.assertIn("повертаю ліміт 40", p.low_note)

    def test_control_probe_fails_keeps_lower(self):
        p = self.plugin()
        self.cfg(p).update(base=36, up={"t": 0, "s": -10, "n": 1})
        self.play(p, 33.0)
        self.assertEqual(self.cfg(p)["base"], 36)
        self.assertEqual(self.cfg(p)["up"]["n"], 2)              # наступна проба — рідше
        self.assertEqual(p._low_base(40), 36)

    def test_trial_never_stuck_mid_held(self):
        """Рев'ю-2 H6: на 36 тримається 2 з 3 вікон (між «не тримає» і «тримає») — проба не вічна: тайм-аут, назад, пауза."""
        p = self.plugin()
        t = self.play(p, 36.5)
        self.assertEqual(p.low_trial["to"], 36)
        t = self.play(p, [36.0, 36.0, 33.0], n=40, t0=t, verdict="mid")
        self.assertIsNone(p.low_trial)
        self.assertEqual(p._low_base(40), 40)
        self.assertIn("не підтвердилось", p.low_note)
        self.play(p, 36.5, t0=t)                                 # одразу знову — ні (пауза після невдалої)
        self.assertIsNone(p.low_trial)

    def test_trial_no_next_step_times_out(self):
        p = self.plugin(floor=36)
        t = self.play(p, 30.0)
        self.play(p, 30.0, n=40, t0=t)                           # 36 не тримає, нижче не можна — тайм-аут
        self.assertIsNone(p.low_trial)
        self.assertEqual(p._low_base(40), 40)

    def test_control_probe_not_every_launch(self):
        """Рев'ю-2 H7: початок контрольної проби записано одразу — вийшов раніше рішення, наступний запуск знову на 36."""
        p = self.plugin()
        self.cfg(p).update(base=36, up={"t": 0, "s": -10, "n": 1})
        self.assertEqual(p._low_base(40), 40)                    # контрольна проба почалась
        self.play(p, 40.0, n=3)                                  # гравець вийшов за пів хвилини
        p._low_session_end()
        self.assertEqual(self.cfg(p)["up"]["n"], 2)
        self.assertEqual(p._low_base(40), 36)                    # наступний запуск — підтверджені 36, не 40

    def test_runs_counted_in_manual_mode(self):
        p = self.plugin()
        self.cfg(p).update(base=36, up={"t": int(time.time()), "s": 0, "n": 1})
        p._mode = lambda: "40"
        self.play(p, 36.0)
        p._low_session_end()
        self.assertEqual(self.cfg(p)["runs"], 1)

    def test_parked_tuning_uses_player_limit(self):
        """Рев'ю-2 H8: підбір на паузі — ліміт гравця, щоб вільні вікна могли зняти паузу."""
        p = self.plugin()
        self.cfg(p)["base"] = 36
        p._tune_entry = lambda a=None: {"parked": {"target": 40}, "applied_level": 2, "steps": 4}
        self.assertEqual(p._low_base(40), 40)

    def test_options_and_callable(self):
        import asyncio
        p = self.plugin()
        p.sfg = 2
        self.assertEqual(p._low_opts(40), [36, 35, 32, 30])       # з MAKO ×2 — вихід 72 / 70 / 64 / 60 у межах VRR
        self.assertEqual(p._low_opts(30), [])
        self.assertEqual(p._low_opts(36), [35, 32, 30])
        p.device["vrr_range"] = [48, 70]
        self.assertEqual(p._low_opts(40), [35, 32, 30])           # верхня межа VRR
        p.device.update(tv=True, vrr=False, max_hz=60)
        p.sfg = 1
        self.assertEqual(p._low_opts(40), [30])                   # телевізор без VRR — рівні дільники
        p2 = self.plugin(floor=None)
        self.assertTrue(asyncio.run(p2.set_game_low_floor(APP, 32)))
        self.assertEqual(self.cfg(p2)["floor"], 32)
        self.assertFalse(asyncio.run(p2.set_game_low_floor(APP, 33)))
        self.assertTrue(asyncio.run(p2.set_game_low_floor(APP, None)))
        self.assertNotIn("bat:40", p2.games[APP]["low"])
        p2.games[APP].pop("limit_bat")
        self.assertFalse(asyncio.run(p2.set_game_low_floor(APP, 35)))   # «як для всіх ігор» — не можна


# ------------------------------------------------------------------ №4 відеопам'ять

class GttHistory(unittest.TestCase):
    def test_gtt_tick_history(self):
        p = plugin()
        p._gtt_forecast = quiet
        p._gtt_claim = lambda: False
        p._gtt_clean = lambda now: True                          # чиста гра (завантаження — окремий тест)
        seq = [(0, 0.60), (60, 0.70), (120, 0.81), (180, 0.86), (200, 0.87), (220, 0.88), (240, 0.91), (248, 0.915),
               (256, 0.92), (264, 0.92), (272, 0.925), (280, 0.93), (288, 0.93), (296, 0.93), (300, 0.93), (306, 0.96)]
        for live, frac in seq:
            p.live_sm_s = float(live)
            with mock.patch.object(main.Plugin, "_gtt", classmethod(lambda cls: (int(frac * 8e9), int(8e9)))):
                p._gtt_tick(1000.0 + live)
        s = p._gtt_session()
        self.assertEqual(s["at"], {"60": 0.7, "180": 0.86, "300": 0.93})
        self.assertEqual(s["hi90_s"], 66)                        # 240 → 306 с вище 90 %
        self.assertEqual(s["reach"], {"0.8": 120, "0.9": 240, "0.95": 306})
        self.assertGreater(s["rate_pm"], 0)

    def test_hi90_not_counted_while_loading(self):
        p = plugin()
        p._gtt_forecast, p._gtt_claim = quiet, (lambda: False)
        p._gtt_clean = lambda now: False                         # завантаження рівня / пауза
        for i in range(10):
            with mock.patch.object(main.Plugin, "_gtt", classmethod(lambda cls: (int(0.95 * 8e9), int(8e9)))):
                p._gtt_tick(1000.0 + i * 4)
        self.assertEqual(p._gtt_session()["hi90_s"], 0)

    def test_mem_drop_effective_by_time_to_90(self):
        self.assertTrue(main.Plugin._mem_later({"to90": 180}, 480, 900))     # з 3 до 8 хв — діє, хоч пік той самий
        self.assertTrue(main.Plugin._mem_later({"to90": 180}, None, 600))    # не дійшла за довшу гру
        self.assertFalse(main.Plugin._mem_later({"to90": 180}, 200, 900))
        self.assertFalse(main.Plugin._mem_later({"to90": None}, None, 900))


class MemExhausted(T.Base):
    def test_no_pointless_drop(self):
        p = self.plugin()
        self.put({"engine": "unreal", "mem_drop": 1, "applied_level": 2,
                  "applied_values": {"sg.TextureQuality": "1", "sg.ShadowQuality": "2"},
                  "original": {"sg.TextureQuality": "3"}})
        p._gtt_hits_add = quiet
        p._gtt_mark(APP, int(7.9e9), int(8e9))
        e = self.tune()[KEY]
        self.assertEqual(e["mem_drop"], 1)                       # текстури вже «середні» — не знижуємо марно
        self.assertEqual(e["mem_exhausted"]["why"], "floor")
        self.assertIn("безпечного мінімуму", " ".join(ev["body"] for ev in p.events))

    def test_not_applied_detected(self):
        e = {"mem_drop": 2, "applied_values": {"sg.TextureQuality": "3"}, "original": {"sg.TextureQuality": "3"}}
        self.assertEqual(main.Plugin._mem_state(e), "not_applied")
        self.assertIsNone(main.Plugin._mem_state({"mem_drop": 1, "applied_values": {"sg.TextureQuality": "2"},
                                                  "original": {"sg.TextureQuality": "3"}}))
        self.assertEqual(main.Plugin._mem_state({"mem_noop": True}), "noop")


if __name__ == "__main__":
    unittest.main()
