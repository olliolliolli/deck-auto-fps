"""1.0: стабільність легких ігор. War in the North (20.12): GPU 1–8 % на апаратному мінімумі 800 МГц, пам'ять 400↔800 МГц,
40 FPS з MAKO ×2 тримає, а ривків ~16–28/хв; на «Продуктивному» ривків немає. Детектор «легка гра на найнижчих частотах»,
кроки турбо → профіль ↑ → фіксована помірна частота GPU, «стабільний рівень» гри з терміном і старт з нього, захист
CPU-голодування, повернення авто після гри / при вивантаженні, max_quiet не нижче рівня, графіка й ліміт не змінюються,
діагностика частот у sessions.jsonl / пульсі і порада радника «генерація кадрів не потрібна»."""
import logging
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
d = types.ModuleType("decky")
d.logger = logging.getLogger("t")
d.DECKY_USER_HOME = _home.isolate()
d.DECKY_PLUGIN_DIR = ROOT


async def _emit(*a, **k):
    pass


d.emit = _emit
sys.modules.setdefault("decky", d)
import main  # noqa: E402
import advisor as ADV  # noqa: E402

APP = "2523770"
LEGION = [{"profile": "low-power", "boost": False}, {"profile": "balanced", "boost": False},
          {"profile": "balanced", "boost": True}, {"profile": "performance", "boost": False},
          {"profile": "performance", "boost": True}]
TOAST = "AutoFPS: плавність"


class FakePw:
    available, kind, boost_ok, error = True, "profiles", True, ""

    def __init__(self):
        self.levels = [dict(x) for x in LEGION]
        self.cur, self.applied, self.restored = 1, [], []

    def key(self, i):
        lv = self.levels[i]
        return f"p:{lv['profile']}:{'b' if lv['boost'] else 'n'}"

    def index_of(self, key):
        for i in range(len(self.levels)):
            if self.key(i) == key:
                return i
        return None

    def label(self, i):
        return "—" if i is None else self.key(i)

    def snapshot(self):
        return {"profile": "low-power", "boost": "enabled"}

    def apply(self, i):
        self.cur = i
        self.applied.append(i)
        return True

    def current_profile(self):
        return self.levels[self.cur]["profile"]

    def restore(self, snap):
        self.restored.append(snap)


class FakeGc:
    available, min, max = True, 800, 2700

    def __init__(self):
        self.lvl, self.clk, self.calls = "auto", None, []

    def snapshot(self):
        return {"level": self.lvl, "clock": self.clk}

    def set_clock(self, mhz):
        self.lvl, self.clk = "manual", mhz
        self.calls.append(mhz)
        return True

    def set_auto(self):
        self.lvl = "auto"
        self.calls.append("auto")
        return True

    def level(self):
        return self.lvl

    def clock(self):
        return self.clk

    def restore(self, snap):
        if snap.get("level") == "manual" and snap.get("clock"):
            self.set_clock(snap["clock"])
        else:
            self.lvl = snap.get("level") or "auto"
            self.calls.append(self.lvl)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for p in (mock.patch.object(main, "_save_json"),
                  mock.patch.object(main.Plugin, "RESTORE_FILE", os.path.join(self.tmp, "restore.json"))):
            p.start()
            self.addCleanup(p.stop)
        self.t0 = time.time()

    def plugin(self, quiet="max_quiet", games=None):
        p = main.Plugin()
        p.settings = dict(main.DEFAULT_SETTINGS, quiet=quiet, mode="40", bat_mode="same", ac_mode="same",
                          idle_fps=False, stable_mode=False, auto_tdp="battery")
        p.events, p.loop, p.io = [], None, None
        p.device = {"id": "legion_go_s", "res": [1920, 1200], "quality_target": 40, "vrr": True, "max_hz": 120,
                    "tiers": [30, 40, 60, 120]}
        p.games = games if games is not None else {}
        p.reader = main.LogReader()
        p.pw, p.gc = FakePw(), FakeGc()
        p.gpu_orig = p.tdp_orig = None
        p._reset_game_state()
        p._game_name = lambda a: "Гра"
        p.appid, p.pid, p.ac = APP, 11, False
        p.game_started = self.t0 - 1800
        p.cur_info = {"appid": APP, "pid": 11, "mangohud": 1}
        p.phase, p.base, p.mult, p.sfg = "manual", 40, 2, 2
        p.telemetry = {"temp": 60}
        # керування живленням уже йде: «Збалансований без турбо», спуск
        p.tdp_state, p.tdp_cur, p.tdp_orig, p._tdp_snap, p._tdp_gen = "descending", 1, {}, {"profile": "x"}, 1
        return p

    @staticmethod
    def feed(p, now, gpu=5.0, stutter=True, mem=False, span=100):
        """Чиста гра за останні span с: кадри 25 мс (40 FPS), кожен 10-й — 80 мс (ривок), GPU майже вільний."""
        rows = []
        for k in range(int(span * 4)):
            ft = 80.0 if stutter and k % 10 == 5 else 25.0
            rows.append((now - span + k * 0.25, ft, mem and ft > 30, False, gpu))
        p.sm_clean = rows
        p.sm_gpu = [(now - span + 10 * j, gpu, 40.0) for j in range(1, int(span // 10) + 1)]
        p.gpu_hw = [(now - 5, 800.0, 3268.0, gpu, 400.0), (now - 4, 800.0, 3270.0, gpu, 800.0),
                    (now - 3, 800.0, 3266.0, gpu, 400.0)]

    def run_steps(self, p, n, **kw):
        now = self.t0 + 200
        for _ in range(n):
            self.feed(p, now, **kw)
            p._stab_tick(now)
            now += 130
        return now


# ------------------------------------------------------------------ 1. детектор

class Detector(Base):
    def st(self, p, now):
        since = now - 100
        return p._smooth(since, span=120, now=now), since

    def test_light_game_with_stutters_yes(self):
        p = self.plugin()
        now = self.t0 + 200
        self.feed(p, now)
        st, since = self.st(p, now)
        info = p._stab_light(st, since)
        self.assertIsNotNone(info)
        self.assertLess(info["gpu"], 35)
        self.assertGreater(info["stut"], 6)

    def test_heavy_game_with_stutters_no(self):
        p = self.plugin()
        now = self.t0 + 200
        self.feed(p, now, gpu=80.0)
        st, since = self.st(p, now)
        self.assertIsNone(p._stab_light(st, since))           # GPU навантажений — «не тягне», а не частоти

    def test_smooth_light_game_no(self):
        p = self.plugin()
        now = self.t0 + 200
        self.feed(p, now, stutter=False)
        st, since = self.st(p, now)
        self.assertIsNone(p._stab_light(st, since))

    def test_memory_and_gtt_no(self):
        p = self.plugin()
        now = self.t0 + 200
        self.feed(p, now, mem=True)                            # ривки — сплески підкачки
        st, since = self.st(p, now)
        self.assertIsNone(p._stab_light(st, since))
        self.feed(p, now)
        p.gtt_peak = 0.9                                       # відеопам'ять майже повна
        st, since = self.st(p, now)
        self.assertIsNone(p._stab_light(st, since))

    def test_freeze_and_hang_no(self):
        p = self.plugin()
        now = self.t0 + 200
        self.feed(p, now)
        st, since = self.st(p, now)
        p.reader.frozen_s = 6.0
        self.assertIsNone(p._stab_light(st, since))
        p.reader.frozen_s, p.hung = 0.0, True
        self.assertIsNone(p._stab_light(st, since))

    def test_not_holding_target_no(self):
        p = self.plugin()
        p.base = 60                                            # 40 FPS при ліміті 60 — не тримає ціль
        now = self.t0 + 200
        self.feed(p, now)
        st, since = self.st(p, now)
        self.assertIsNone(p._stab_light(st, since))

    def test_single_burst_not_stable(self):
        p = self.plugin()
        now = self.t0 + 200
        self.feed(p, now, stutter=False)
        # усі ривки — в одному 30-с відрізку (одна важка сцена / підвантаження)
        p.sm_clean = [(t, 80.0 if (now - 100 <= t < now - 75 and int(t * 4) % 6 == 0) else ft, m, r, g)
                      for t, ft, m, r, g in p.sm_clean]
        st, since = self.st(p, now)
        self.assertFalse(p._stab_stutter_stable(st))

    def test_first_two_minutes_no_step(self):
        p = self.plugin()
        p.game_started = self.t0 + 100                         # гра йде 100 с
        self.feed(p, self.t0 + 200)
        p._stab_tick(self.t0 + 200)
        self.assertEqual(p.tdp_cur, 1)
        self.assertEqual(p.stab_steps, 0)

    def test_loading_windows_not_clean(self):
        p = self.plugin()
        now = self.t0 + 200
        # екран завантаження: ~8 FPS — у «чисту гру» не потрапляє, кроків немає
        p.sm_frames = [(now - 9 + k * 0.25, 125.0, False, False, 3.0) for k in range(36)]
        p.sm_t = 0.0
        p._smooth_tick(now)
        self.assertEqual(p.sm_clean, [])
        p._stab_tick(now)
        self.assertEqual(p.stab_steps, 0)

    def test_vrr_no(self):
        p = self.plugin()
        p.settings["mode"] = "vrr"
        now = self.t0 + 200
        self.feed(p, now)
        st, since = self.st(p, now)
        self.assertIsNone(p._stab_light(st, since))


# ------------------------------------------------------------------ 2. кроки

class Steps(Base):
    def test_sequence_turbo_profile_gpu(self):
        p = self.plugin()
        with self.assertLogs(main.decky.logger, "INFO") as cm:
            self.run_steps(p, 6)
        self.assertEqual(p.pw.applied[:3], [2, 3, 4])          # турбо → «Продуктивний» → його турбо
        self.assertEqual(p.tdp_cur, 4)
        self.assertEqual(p.gc.calls, [1200, 1500])            # далі — фіксована помірна частота, не вище 1500
        self.assertEqual(p.stab_gpu, 1500)
        self.assertEqual(p.gpu_state, "stab")
        self.assertEqual(p.stab_steps, 5)
        self.assertEqual(p.stab_from, "p:balanced:n")
        steps = [r for r in cm.output if "стабільність: легка гра йде ривками на найнижчих частотах" in r]
        self.assertEqual(len(steps), 5)                       # один рядок на крок…
        self.assertIn("GPU 5 %", steps[0])                    # …з даними
        self.assertIn("частота GPU 800 МГц", steps[0])
        self.assertIn("пам'яті", steps[0])
        self.assertIn("CPU 3268 МГц", steps[0])
        self.assertIn("ривків ~", steps[0])
        self.assertTrue(any("нікуди" in r for r in cm.output))
        self.assertEqual(sum(1 for e in p.events if e["title"] == TOAST), 1)   # тост — один за сесію
        self.assertIn("плавність важливіша за 1–2 Вт", p.events[-1]["body"])

    def test_one_step_per_two_minutes(self):
        p = self.plugin()
        now = self.t0 + 200
        self.feed(p, now)
        p._stab_tick(now)
        self.feed(p, now + 60)
        p.stab_eval_t = 0.0
        p._stab_tick(now + 60)                                 # за хвилину — ще ні
        self.assertEqual(p.pw.applied, [2])

    def test_descending_stops_and_floor_holds(self):
        p = self.plugin()
        self.run_steps(p, 1)
        self.assertEqual(p.tdp_state, "settled")
        self.assertEqual(p._tdp_down(p.tdp_cur), None)         # тихіше за рівень не йдемо
        self.assertTrue(p.tdp_rescued)                         # проб 0.96 у цій сесії вже немає
        self.assertFalse(p._probe_allowed())

    def test_hot_skips_power_goes_gpu(self):
        p = self.plugin()
        p.telemetry = {"temp": 79}                             # вище цілі max_quiet (75 °C)
        self.run_steps(p, 1)
        self.assertEqual(p.pw.applied, [])
        self.assertEqual(p.gc.calls, [1200])

    def test_tdp_off_only_gpu(self):
        p = self.plugin()
        p.tdp_state, p.tdp_cur = "off", None                   # живленням не керуємо (зарядка, профіль гравця)
        self.run_steps(p, 1)
        self.assertEqual(p.pw.applied, [])
        self.assertEqual(p.stab_gpu, 1200)

    def test_power_user_nothing(self):
        p = self.plugin()
        p.power_user = True
        self.run_steps(p, 2)
        self.assertEqual(p.pw.applied, [])
        self.assertEqual(p.gc.calls, [])

    def test_normal_gpu_tuner_does_not_override(self):
        p = self.plugin()
        p.tdp_state, p.tdp_cur = "off", None
        self.run_steps(p, 1)
        p._gpu_tick(self.t0 + 400)                             # auto_gpu_clock вимкнено — але частоту тримаємо ми
        self.assertEqual(p.gc.lvl, "manual")
        self.assertEqual(p.gc.clk, 1200)


# ------------------------------------------------------------------ 3. рівень гри, старт з нього, повторна перевірка

class Mark(Base):
    def test_level_saved_and_next_launch_starts_there(self):
        p = self.plugin()
        self.run_steps(p, 2)
        p._stab_session_end()
        rec = p.games[APP]["stable"]
        self.assertEqual((rec["pw"], rec["gpu"], rec["from"]), ("p:performance:n", None, "p:balanced:n"))
        self.assertEqual(p.games[APP]["marks"]["stable"]["n"], 1)
        # наступний запуск: max_quiet, спуск від стелі — але не нижче рівня
        q = self.plugin(games=p.games)
        q.tdp_state, q.tdp_cur, q.tdp_orig = "off", None, None
        q._stab_load()
        self.assertEqual(q.stab_pw, "p:performance:n")
        q._tdp_begin()
        self.assertEqual(q.tdp_cur, 3)
        self.assertEqual(q._quiet_allowed(), [3])
        self.assertEqual(q._tdp_clamp(0), 3)

    def test_gpu_level_applied_on_next_launch(self):
        g = {APP: {"stable": {"dev": "legion_go_s", "pw": "p:performance:b", "gpu": 1200, "from": "p:balanced:n"},
                   "marks": {"stable": {"t": int(time.time()), "n": 1, "s": 0}}}}
        p = self.plugin(games=g)
        p._stab_load()
        self.assertEqual(p.stab_gpu_want, 1200)
        p._stab_tick(self.t0 + 30)                             # гра на рівні — частота одразу
        self.assertEqual(p.gc.clk, 1200)
        self.assertEqual(p.stab_gpu, 1200)

    def test_other_device_ignored(self):
        g = {APP: {"stable": {"dev": "steam_deck", "pw": "p:performance:n"}}}
        p = self.plugin(games=g)
        p._stab_load()
        self.assertIsNone(p.stab_pw)

    def due_games(self, pw="p:performance:n", gpu=None):
        return {APP: {"stable": {"dev": "legion_go_s", "pw": pw, "gpu": gpu, "from": "p:balanced:n", "t": 1},
                      "marks": {"stable": {"t": int(time.time()), "n": 1, "s": 0}}, "sess_n": 10}}

    def test_retest_fails_back_and_mark_stronger(self):
        p = self.plugin(games=self.due_games())
        p._stab_load()                                         # 10 сесій — сходинка нижче
        self.assertEqual(p.stab_pw, "p:balanced:b")
        self.assertEqual(p.stab_probe, {"pw": "p:performance:n", "gpu": None})
        p.tdp_cur = 2
        self.run_steps(p, 1)                                   # ривки повернулись — одразу назад
        self.assertEqual(p.tdp_cur, 3)
        self.assertEqual(p.stab_pw, "p:performance:n")
        self.assertIsNone(p.stab_probe)
        p._stab_session_end()
        self.assertEqual(p.games[APP]["stable"]["pw"], "p:performance:n")
        self.assertEqual(p.games[APP]["marks"]["stable"]["n"], 2)   # наступна перевірка — рідше
        q = self.plugin(games=p.games)
        q.games[APP]["sess_n"] = 25
        q._stab_load()
        self.assertIsNone(q.stab_probe)                        # 10 × 2 сесій ще не минуло

    def test_retest_success_lowers(self):
        p = self.plugin(games=self.due_games())
        p._stab_load()
        p.live_sm_s = 700                                      # 10+ хв чистої гри без ривків
        p._stab_session_end()
        self.assertEqual(p.games[APP]["stable"]["pw"], "p:balanced:b")
        self.assertEqual(p.games[APP]["marks"]["stable"]["n"], 1)
        self.assertEqual(p.games[APP]["marks"]["stable"]["s"], 10)

    def test_retest_short_session_keeps(self):
        p = self.plugin(games=self.due_games())
        p._stab_load()
        p.live_sm_s = 200
        p._stab_session_end()
        self.assertEqual(p.games[APP]["stable"]["pw"], "p:performance:n")

    def test_retest_to_start_level_drops_record(self):
        p = self.plugin(games=self.due_games(pw="p:balanced:b"))
        p._stab_load()
        self.assertIsNone(p.stab_pw)                           # нижче — сходинка, де ривки побачили вперше
        p.live_sm_s = 700
        p._stab_session_end()
        self.assertNotIn("stable", p.games[APP])
        self.assertNotIn("stable", p.games[APP].get("marks") or {})

    def test_retest_gpu_first(self):
        p = self.plugin(games=self.due_games(pw="p:performance:b", gpu=1500))
        p._stab_load()
        self.assertEqual((p.stab_pw, p.stab_gpu_want), ("p:performance:b", None))


# ------------------------------------------------------------------ 4. захист CPU-голодування, повернення авто

class Gpu(Base):
    def test_cpu_starvation_drops_clock(self):
        p = self.plugin()
        now = self.t0 + 500
        p.tdp_state, p.tdp_cur = "off", None
        p._stab_set_gpu(1200, "(тест)")
        p.stab_gpu_t, p.stab_steps = now - 30, 1
        p.gpu_hw = [(now - i, 1200.0, 1300.0, 40.0, 800.0) for i in range(10)]
        p._perf_window = lambda now, span=12.0: (True, 40.0, 40.0)
        p._stab_gpu_tick(now)
        self.assertIsNone(p.stab_gpu)
        self.assertTrue(p.stab_gpu_block)
        self.assertEqual(p.gc.lvl, "auto")
        self.assertIsNone(p._stab_next_gpu())                 # у цій грі фіксацію більше не ставимо
        p._stab_session_end()
        rec = p.games[APP]["stable"]
        self.assertIsNone(rec["gpu"])
        self.assertTrue(rec["gpu_block"])

    def test_no_starvation_in_menu(self):
        p = self.plugin()
        now = self.t0 + 500
        p._stab_set_gpu(1200, "(тест)")
        p.stab_gpu_t = now - 30
        p.gpu_hw = [(now - i, 1200.0, 1300.0, 40.0, 800.0) for i in range(10)]
        p._perf_window = lambda now, span=12.0: (False, None, None)
        p._stab_gpu_tick(now)
        self.assertEqual(p.stab_gpu, 1200)

    def test_auto_after_game(self):
        p = self.plugin()
        p.tdp_state, p.tdp_cur = "off", None
        self.run_steps(p, 1)
        self.assertEqual(p.gc.lvl, "manual")
        p._session_end(self.t0 + 400, switch=True)
        self.assertEqual(p.gc.lvl, "auto")                     # знімок «як було» — авто
        self.assertIsNone(p.stab_gpu)
        self.assertIsNone(p.gpu_orig)

    def test_auto_on_unload(self):
        p = self.plugin()
        p.tdp_state, p.tdp_cur = "off", None
        self.run_steps(p, 1)
        p._restore_all_sync(budget=1.0)
        self.assertEqual(p.gc.lvl, "auto")

    def test_restore_on_start_remembers_gpu(self):
        p = self.plugin()
        p.tdp_state, p.tdp_cur = "off", None
        saved = {}
        p._remember_orig = lambda kind, snap: saved.setdefault(kind, snap)
        self.run_steps(p, 1)
        self.assertEqual(saved.get("gpu"), {"level": "auto", "clock": None})   # плагін упаде — поверне авто


# ------------------------------------------------------------------ 5. тихий режим не опускає нижче рівня

class Quiet(Base):
    def test_max_quiet_not_below_mark(self):
        p = self.plugin(quiet="max_quiet")
        p.stab_pw = "p:balanced:b"
        p.tdp_cur, p.tdp_key = 2, "k"
        self.assertEqual(p._quiet_allowed(), [2])              # стеля max_quiet — 1, але рівень 2 важливіший
        self.assertIsNone(p._tdp_down(2))
        self.assertFalse(p._tdp_probe_start(2))               # пробний спуск 0.96 — теж ні
        self.assertEqual(p._tdp_clamp(0), 2)

    def test_quiet_off_floor(self):
        p = self.plugin(quiet="off")
        p.stab_pw = "p:balanced:b"
        self.assertEqual(p._tdp_down(3), 2)
        self.assertIsNone(p._tdp_down(2))

    def test_temperature_ceiling_wins(self):
        p = self.plugin(quiet="max_quiet")
        p.stab_pw, p.quiet_ceil = "p:performance:n", 1        # охолодження тихого режиму — стеля 1
        self.assertEqual(p._quiet_allowed(), [0, 1])

    def test_no_save_and_no_lowest_toast_at_floor(self):
        p = self.plugin(quiet="max_quiet")
        p.stab_pw, p.tdp_cur, p.tdp_key = "p:balanced:b", 2, "k"
        p._tdp_save()
        self.assertNotIn("tdp", p.games.get(APP, {}))         # сходинку тримає рівень, а не потреба у FPS
        self.assertNotIn("quiet_pair", p.games.get(APP, {}))


# ------------------------------------------------------------------ 6. графіка й ліміт FPS не змінюються

class NoGraphics(Base):
    def test_steps_do_not_touch_graphics_or_limit(self):
        p = self.plugin()
        calls = []
        for n in ("_modify_tune", "_quiet_mark", "_quiet_set_res", "_step_down", "_fg_rough", "_gfx_reopen",
                  "_arb_claim", "_apply"):
            setattr(p, n, (lambda name: lambda *a, **k: calls.append(name))(n))
        self.run_steps(p, 6)
        self.assertEqual(calls, [])
        self.assertEqual(p.base, 40)
        self.assertIsNone(p.arb)
        self.assertIsNone(p.quiet_next)
        self.assertTrue(any("стабільність" in x for x in p.arb_log))   # у журнал рішень арбітра — так

    def test_monitor_does_not_lower_limit(self):
        p = self.plugin()
        p.phase = "locked"
        now = self.t0 + 200
        self.feed(p, now)
        calls = []
        p._step_down = lambda *a, **k: calls.append("step_down")
        p._gpu_rescue = lambda why: False
        p._tdp_rescue = lambda: calls.append("tdp_rescue")
        p.sm_bad = p.SM_BAD_WINDOWS - 1
        self.assertFalse(p._smooth_monitor(now, 40.0))
        self.assertEqual(calls, [])

    def test_fg_advice_does_not_lower_graphics(self):
        p = self.plugin()
        p.tdp_state = "off"
        now = self.t0 + 200
        self.feed(p, now)
        calls = []
        p._fg_rough = lambda st: calls.append("fg_rough")
        p.fg_bad = p.SM_BAD_WINDOWS
        p._fg_advice_tick(now)
        self.assertEqual(calls, [])

    def test_rough_excuse_light_game(self):
        p = self.plugin()
        now = self.t0 + 200
        self.feed(p, now)
        p.game_started = now - 100
        st = p._smooth(now - 100, span=120, now=now)
        self.assertIn("легка гра", p._rough_excuse(st, 40) or "")
        self.feed(p, now, gpu=80.0)
        st = p._smooth(now - 100, span=120, now=now)
        self.assertIsNone(p._rough_excuse(st, 40))             # важка гра — вирок «нерівно» діє, як раніше


# ------------------------------------------------------------------ 7. діагностика і радник

class Diagnostics(Base):
    def test_reader_mem_clock_and_stats(self):
        r = main.LogReader()
        r.cols = {c: i for i, c in enumerate(
            "fps,frametime,cpu_load,gpu_load,cpu_temp,gpu_core_clock,gpu_mem_clock,ram_used,cpu_mhz".split(","))}
        out = []
        for i, (clk, mclk) in enumerate([(800, 400), (800, 800), (800, 400), (1100, 937), (800, 400)]):
            r._row(["40", "25", "10", "3", "50", str(clk), str(mclk), "4.4", str(3268 + i)], out)
        self.assertEqual(r.hw[0], (800.0, 3268.0, 3.0, 400.0))
        p = self.plugin()
        p.reader = r
        s = p._clk_stats()
        self.assertEqual(s["gpu_mclk_med"], 400)
        self.assertEqual(s["gpu_min_share"], 0.8)

    def test_session_health_fields(self):
        p = self.plugin()
        p.sess_gpu_all = [4.0] * 20
        p.stab_pw, p.stab_steps = "p:performance:n", 2
        h = p._session_health()
        for k in ("gpu_mclk_med", "gpu_min_share", "gpu_load_med", "stable"):
            self.assertIn(k, h)
        self.assertEqual(h["gpu_load_med"], 4.0)
        self.assertEqual(h["stable"]["pw"], "p:performance:n")

    def test_heartbeat_has_clock_fields(self):
        p = self.plugin()
        jobs = []
        p.watch = object()
        p._watch_submit = jobs.append
        p.hb_t = 0.0
        p._heartbeat_tick(self.t0)
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        base = job.__closure__[job.__code__.co_freevars.index("base")].cell_contents
        self.assertIn("gpu_mclk_med", base)
        self.assertIn("gpu_min_share", base)

    def rec(self, gpu, mult=2):
        return {"bat_s": 0, "prof": {}, "base": 40, "mako": {"mult": mult, "perf": False}, "mako_share": 0.29,
                "gpu_load_med": gpu}

    def test_advisor_fg_light(self):
        items = ADV.advise(self.rec(5.0), {"tune": {"bound": "gpu"}})
        ids = [i["id"] for i in items]
        self.assertIn("fg_light", ids)
        self.assertNotIn("mako_cost", ids)                    # «MAKO забирає GPU» тут суперечило б
        body = [i for i in items if i["id"] == "fg_light"][0]["body"]
        self.assertIn("генерація кадрів не потрібна", body)
        self.assertIn("60–80 FPS", body)

    def test_advisor_no_fg_light_when_loaded_or_no_mako(self):
        self.assertNotIn("fg_light", [i["id"] for i in ADV.advise(self.rec(45.0), {"tune": {"bound": "gpu"}})])
        self.assertNotIn("fg_light", [i["id"] for i in ADV.advise(self.rec(5.0, mult=0), {})])
        self.assertNotIn("fg_light", [i["id"] for i in ADV.advise(self.rec(None), {})])


if __name__ == "__main__":
    unittest.main()
