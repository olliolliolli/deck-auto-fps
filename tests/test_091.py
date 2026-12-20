"""0.91: тихий режим — стеля живлення, пріоритети «ціль рівно > найменша потужність > якість», пара
«графіка + живлення», 1440×900 у вимогливих іграх, температурний контур, міграція, вимкнення для гри;
виправлення журналу (спам «підбір графіки знову», хибне «середнє тримає»)."""
import logging
import os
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
import autofps_common as C  # noqa: E402
import autotune as AT  # noqa: E402
import res_fix as RF  # noqa: E402

# сходинки Legion Go S (лог старту): Тихий; Збалансований без/з турбо; Продуктивний без/з турбо
LEGION = [{"profile": "low-power", "boost": False}, {"profile": "balanced", "boost": False},
          {"profile": "balanced", "boost": True}, {"profile": "performance", "boost": False},
          {"profile": "performance", "boost": True}]


class FakePw:
    available, kind, boost_ok, error = True, "profiles", True, ""

    def __init__(self, levels=LEGION):
        self.levels = [dict(x) for x in levels]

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

    snap = None

    def snapshot(self):
        # як справжній PowerCtl.snapshot(): рядки steamosctl, турбо — «enabled» / «disabled»
        return dict(self.snap or {"profile": "low-power", "boost": "enabled"})


def plugin(quiet="max_quiet", now=None):
    now = now or time.time()
    p = main.Plugin.__new__(main.Plugin)
    p.settings = {"mode": "40", "power_profiles": False, "stable_mode": True, "auto_tdp": "battery",
                  "autotune": True, "quiet": quiet}
    p.device = {"id": "legion_go_s", "vrr": True, "tiers": [30, 40, 47, 60, 90, 120], "max_hz": 120,
                "res": [1920, 1200]}
    p.ac, p.appid, p.base, p.mult, p.sfg = False, "7", 40, 2, 2
    p.phase, p.phase_t, p.game_started = "manual", now - 600, now - 600
    p.games, p.events, p.notes, p.sets, p.emits = {}, [], [], [], []
    p._notify = lambda t, b: p.notes.append((t, b))
    p._emit = lambda name, *a: p.emits.append(name)
    p.pw = FakePw()
    p.tdp_state, p.tdp_cur, p.tdp_orig, p.tdp_last, p.tdp_floor, p.tdp_key = "off", None, None, 0.0, -1, "k"
    p.tdp_samples, p.tdp_good, p.tdp_bad, p.tdp_edge, p.tdp_ref = [], 0, 0, 0, None
    p.hot, p.power_user, p.tuning, p.thermal_owned = False, False, False, False
    p.gpu_state, p.gpu_cur, p.boost_variant = "off", None, None
    p.sm_clean, p.sm_gpu, p.sm_level_t, p.sm_power_t = [], [], 0.0, 0.0
    p.game_bound, p.quiet_turbo, p.quiet_ceil, p.qt_hot_since, p.qt_cool_since = None, False, None, 0.0, 0.0
    p.quiet_marked, p.quiet_plans, p.quiet_temp, p.quiet_gfx_can = set(), set(), False, False
    p.quiet_res_on, p.manual_res, p.tune_level, p.quiet_tune_mark = False, False, 3, None
    p.live_sm_s = 600.0                          # 0.95: тихий режим змінює графіку лише після 2 хв чистої гри

    def tdp_set(i, why=""):
        p.sets.append((i, why))
        p.tdp_cur = i
    p._tdp_set = tdp_set
    p._tdp_restore = lambda: None
    p._perf_window = lambda now, span=12.0: (True, 40.0, 95.0)
    return p


class Ceiling(unittest.TestCase):
    def test_caps(self):
        p = plugin("max_quiet")
        self.assertEqual(p._tdp_top(), 1)                 # «Збалансований» без турбо (≈15 Вт)
        self.assertEqual(p._quiet_allowed(), [0, 1])
        p.settings["quiet"] = "quiet"
        self.assertEqual(p._tdp_top(), 3)                 # «Продуктивний» без турбо
        self.assertEqual(p._quiet_allowed(), [0, 1, 3])   # без «Збалансований + турбо»
        p.settings["quiet"] = "off"
        self.assertEqual(p._tdp_top(), 4)

    def test_saved_turbo_does_not_bypass(self):
        p = plugin("quiet")
        p.games["7"] = {"tdp": {p._tdp_saved_key(): "p:performance:b"}}
        p._tdp_begin()
        self.assertEqual(p.sets[-1][0], 3)                # збережене з турбо → стеля без турбо
        self.assertIn("обмежено тихим режимом", p.sets[-1][1])
        self.assertEqual(p.tdp_state, "settled")

    def test_tuning_quiet_runs_at_cap_not_full(self):
        p = plugin("quiet")
        p.tuning = True
        p._tdp_begin()
        self.assertEqual(p.tdp_state, "max")
        self.assertEqual(p.sets[-1][0], 3)
        self.assertIn("стеля тихого режиму", p.sets[-1][1])

    def test_fg_strict_holds_quiet_level(self):
        p = plugin("quiet")
        p.settings["mode"], p.base = "30", 30           # MAKO, база < 40 — раніше повна потужність
        self.assertEqual(p._tdp_wanted(), "max")
        p._tdp_begin()
        self.assertEqual(p.sets[-1][0], 3)
        self.assertIn("графікою", p.sets[-1][1])

    def test_turbo_only_cpu_bound_quiet(self):
        p = plugin("quiet")
        p.tdp_state, p.tdp_cur = "settled", 3
        p._perf_window = lambda now, span=12.0: (True, 35.0, 95.0)        # GPU зайнятий — не процесор
        with mock.patch.object(main, "_save_json"), mock.patch.object(p, "_run_io", lambda fn: None, create=True):
            self.assertFalse(p._tdp_rescue())
        self.assertFalse(p.quiet_turbo)
        p.quiet_marked = set()
        p.game_bound = "cpu"
        with mock.patch.object(main, "_save_json"):
            self.assertTrue(p._tdp_rescue())
        self.assertEqual(p.sets[-1][0], 4)                 # турбо лише при упорі в процесор
        self.assertTrue(p.games["7"]["quiet_turbo"])

    def test_off_outside_game_restores_player_profile(self):
        p = plugin("max_quiet")
        p.settings.update(stable_mode=False, auto_tdp="off")
        jobs = []
        p._run_io = lambda fn: jobs.append(fn)
        p.tdp_state, p.tdp_orig = "settled", {}
        restored = []
        p._tdp_restore = lambda: restored.append(1)
        p._tdp_begin()
        self.assertEqual((restored, p.tdp_state), ([1], "off"))   # профіль гравця — як без тихого режиму
        self.assertEqual(len(jobs), 1)                    # далі лише перевірка «не вище стелі» у потоці io

    def test_hold_only_leaves_quiet_player_profile(self):
        p = plugin("max_quiet")
        p.settings.update(stable_mode=False, auto_tdp="off")
        p._run_io = lambda fn: fn()
        p._on_loop = lambda fn: fn()
        p._tdp_current_index = lambda: 0                 # гравець сам поставив low-power
        p._tdp_begin()
        self.assertEqual((p.sets, p.tdp_state), ([], "off"))
        p._quiet_hold_pending = False
        p._tdp_current_index = lambda: 4                 # «Продуктивний + турбо» — вище стелі
        p._tdp_begin()
        self.assertEqual((p.sets[-1][0], p.tdp_state), (1, "max"))


class Priority(unittest.TestCase):
    """max_quiet: графіка ↓ раніше за живлення ↑; пара запам'ятовується й з неї стартує наступний запуск."""

    def test_plan_order(self):
        # рідна роздільність, не тримає — спершу 1440×900, а не нижча графіка чи живлення
        self.assertEqual(AT.quiet_plan(34, 40, 0, 12, native=True, res_ok=True, can_up=True), "res900")
        # 900p: трохи не дотягує — графіка нижче (автопідбір), живлення не чіпаємо
        self.assertEqual(AT.quiet_plan(36, 40, 0, 12, native=False, res_ok=False, can_up=True), "lower_gfx")
        # мінімальна графіка не тягне — тоді живлення на сходинку вгору
        self.assertEqual(AT.quiet_plan(30, 40, 11, 12, native=False, can_up=True), "power_up")
        # далеко від цілі: навіть мінімум за прогнозом не потягне — одразу живлення
        self.assertEqual(AT.quiet_plan(10, 40, 2, 12, native=False, can_up=True), "power_up")
        self.assertEqual(AT.quiet_plan(30, 40, 11, 12, native=False, can_up=False), "advise")
        self.assertEqual(AT.quiet_plan(41, 40, 3, 12), "ok")
        self.assertEqual(AT.quiet_plan(41, 40, 3, 12, native=False, rough=True), "lower_gfx")

    def test_tuning_starts_on_balanced_and_saves_pair(self):
        p = plugin("max_quiet")
        p.tuning = True
        with mock.patch.object(main, "_save_json"):
            p._tdp_begin()
        # підбір графіки — на «Збалансований без турбо» (≈15 Вт), не на 8 Вт і не на «Продуктивний + турбо»
        self.assertEqual((p.tdp_state, p.sets[-1][0]), ("max", 1))
        self.assertEqual(p.games["7"]["quiet_pair"]["pw"], "p:balanced:n")

    def test_next_session_starts_from_pair(self):
        p = plugin("max_quiet")
        p.games["7"] = {"quiet_pair": {"pw": "p:balanced:n", "lvl": 4, "dev": "legion_go_s"},
                        "tdp": {"x": "p:performance:b"}}
        p._tdp_begin()
        self.assertEqual((p.tdp_state, p.sets[-1][0]), ("settled", 1))
        self.assertIn("пара", p.sets[-1][1])

    def test_pair_above_soft_cap_is_allowed(self):
        p = plugin("max_quiet")
        p.games["7"] = {"quiet_pair": {"pw": "p:performance:n", "lvl": 11, "dev": "legion_go_s"}}
        self.assertEqual(p._quiet_allowed(), [0, 1, 3])    # м'яка стеля: мінімальна графіка не тримала
        p._tdp_begin()
        self.assertEqual(p.sets[-1][0], 3)

    def test_tune_tick_res_first_then_power(self):
        now = time.time()
        p = plugin("max_quiet", now)
        p.tuning, p.tdp_state, p.tdp_cur = True, "max", 0
        p.tm_saved_n, p.tm_gpu = 6, [97.0] * 5
        entry = {"steps": 12, "level": 0, "applied_level": 0, "history": []}
        p._tune_entry = lambda appid=None: entry
        p._modify_tune = lambda appid, fn: (fn(entry), True)[1]
        with mock.patch.object(main, "_save_json"):
            self.assertTrue(p._quiet_tune_tick(32.0))        # рідна роздільність не тримає 40
        self.assertEqual(p.games["7"]["quiet_res"], "1440x900")
        self.assertEqual(p.sets, [])                          # живлення не підняли
        self.assertIn("autofps_quiet_res", p.emits)
        # наступний запуск — уже 900p, мінімальна графіка не тягне: живлення на одну сходинку вгору
        q = plugin("max_quiet", now)
        q.games = p.games
        q.tuning, q.tdp_state, q.tdp_cur, q.quiet_res_on = True, "max", 0, True
        q.tm_saved_n, q.tm_gpu = 6, [97.0] * 5
        entry2 = {"steps": 12, "level": 11, "applied_level": 11, "history": [{"level": 11, "p10": 25.0}],
                  "failed": [11], "converged": True}
        q._tune_entry = lambda appid=None: entry2
        q._modify_tune = lambda appid, fn: (fn(entry2), True)[1]
        with mock.patch.object(main, "_save_json"):
            self.assertTrue(q._quiet_tune_tick(25.0))
        self.assertEqual(q.sets[-1][0], 1)                    # без турбо: «Збалансований»
        self.assertEqual(q.games["7"]["quiet_pair"]["pw"], "p:balanced:n")
        self.assertEqual(q.games["7"]["quiet_res"], "1440x900")   # 900p лишається — без коливань між запусками
        self.assertNotIn("history", entry2)
        self.assertNotIn("converged", entry2)

    def test_runtime_shortfall_lowers_graphics_before_power(self):
        p = plugin("max_quiet")
        p.games["7"] = {"quiet_pair": {"pw": "p:low-power:n", "lvl": 3, "dev": "legion_go_s"},
                        "quiet_res": "1440x900"}
        p.tdp_state, p.tdp_cur, p.quiet_gfx_can = "settled", 0, True
        marks = []
        p._quiet_mark = lambda kind, detail: marks.append(kind)
        with mock.patch.object(main, "_save_json"):
            self.assertTrue(p._tdp_rescue())
        self.assertEqual(marks, ["fps"])                      # графіка нижче з наступного запуску
        self.assertEqual(p.sets[-1][0], 1)                    # а зараз — лише в межах м'якої стелі
        self.assertTrue(p.quiet_temp)
        self.assertEqual(p.games["7"]["quiet_pair"]["pw"], "p:low-power:n")   # пару не переписали

    def test_runtime_floor_raises_power_and_pair(self):
        p = plugin("max_quiet")
        p.games["7"] = {"quiet_pair": {"pw": "p:balanced:n", "lvl": 11, "dev": "legion_go_s"},
                        "quiet_res": "1440x900"}
        p.tdp_state, p.tdp_cur, p.quiet_gfx_can = "settled", 1, False
        with mock.patch.object(main, "_save_json"):
            self.assertTrue(p._tdp_rescue())
        self.assertEqual(p.sets[-1][0], 3)                    # наступна без турбо
        self.assertEqual(p.games["7"]["quiet_pair"]["pw"], "p:performance:n")


class Temperature(unittest.TestCase):
    def setup(self, now, smooth="good"):
        p = plugin("max_quiet", now)
        p.tdp_state, p.tdp_cur = "settled", 1
        p._smooth_power = lambda: smooth
        p._vrr = lambda: False
        p.marks = []
        p._quiet_mark = lambda kind, detail: p.marks.append(kind)
        return p

    def test_hot_60s_steps_down_with_margin(self):
        now = time.time()
        p = self.setup(now)
        for k in range(12):
            p._quiet_temp_tick(now + k * 5, 78)                # 78 > 75 — але ще < 60 с
        self.assertEqual(p.sets, [])
        p._quiet_temp_tick(now + 61, 78)
        self.assertEqual(p.sets[-1][0], 0)
        self.assertEqual(p.quiet_ceil, 0)
        self.assertEqual(p._tdp_up(0), None)                   # температурна стеля: вгору не можна

    def test_no_margin_marks_graphics(self):
        now = time.time()
        p = self.setup(now, smooth="mid")
        for k in range(14):
            p._quiet_temp_tick(now + k * 5, 79)
        self.assertEqual((p.sets, p.marks), ([], ["hot"]))     # не просідання FPS — графіка нижче

    def test_hysteresis_and_menu(self):
        now = time.time()
        p = self.setup(now)
        p._quiet_temp_tick(now, 78)
        p._quiet_temp_tick(now + 30, 73)                       # у межах цілі — лічильник скинуто
        self.assertEqual(p.qt_hot_since, 0.0)
        self.assertEqual(p.qt_cool_since, 0.0)                 # 73 > 75 − 4: ще не «охололо»
        p._quiet_temp_tick(now + 35, 70)
        self.assertEqual(p.qt_cool_since, now + 35)
        p._perf_window = lambda now, span=12.0: (False, None, None)   # меню / завантаження
        for k in range(20):
            p._quiet_temp_tick(now + 40 + k * 5, 80)
        self.assertEqual(p.sets, [])

    def test_cooled_lifts_ceiling(self):
        now = time.time()
        p = self.setup(now)
        p.quiet_ceil, p.tdp_cur, p.quiet_gfx_can = 0, 0, True
        p.qt_cool_since = now - 200
        p._quiet_mark = lambda kind, detail: None
        with mock.patch.object(main, "_save_json"):
            self.assertTrue(p._tdp_rescue())
        self.assertEqual(p.quiet_ceil, 1)                     # стеля піднята на одну сходинку
        self.assertEqual(p.sets[-1][0], 1)


class PerGameAndMigration(unittest.TestCase):
    def test_per_game_off(self):
        p = plugin("max_quiet")
        p.games["7"] = {"quiet": "off", "quiet_res": "1440x900"}
        self.assertEqual(p._quiet(), "off")
        self.assertEqual(p._tdp_top(), 4)
        self.assertIsNone(C.quiet_res_for("7", p.settings, p.games, manual="", external=False, applied=True))
        p.games["7"].pop("quiet")
        self.assertEqual(C.quiet_res_for("7", p.settings, p.games, manual="", external=False, applied=True),
                         "1440x900")

    def test_set_game_quiet_callable(self):
        import asyncio
        p = plugin("max_quiet")
        p.phase = "idle"
        saved = []
        p._run_io = lambda fn: fn()
        with mock.patch.object(main, "_save_json", lambda path, data: saved.append(data)):
            self.assertTrue(asyncio.run(p.set_game_quiet("7", False)))
            self.assertEqual(saved[-1]["7"]["quiet"], "off")
            asyncio.run(p.set_game_quiet("7", True))
        self.assertNotIn("quiet", p.games["7"])
        self.assertIn("autofps_quiet_res", p.emits)

    def test_remember_keeps_quiet_keys(self):
        p = plugin("max_quiet")
        p.native_p10 = 40.0
        p.games["7"] = {"quiet": "off", "quiet_pair": {"pw": "p:balanced:n"}, "quiet_res": "1440x900"}
        p._fg_next = lambda appid, m: None
        p._level_key = lambda: "7"
        with mock.patch.object(main, "_save_json"):
            p._remember()
        for k in ("quiet", "quiet_pair", "quiet_res"):
            self.assertIn(k, p.games["7"])

    def test_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            sf, tf = os.path.join(tmp, "s.json"), os.path.join(tmp, "t.json")
            main._save_json(tf, {"7:legion_go_s": {"applied_level": 3, "level": 3, "converged": True,
                                                   "history": [{"level": 3, "p10": 50}]},
                                 "8:legion_go_s": {"applied_level": 2, "user_override": True, "converged": True}})
            p = main.Plugin.__new__(main.Plugin)
            p.settings = {**main.DEFAULT_SETTINGS, "quiet": "off"}       # наявний користувач, до 0.91
            with mock.patch.object(main, "SETTINGS_FILE", sf), mock.patch.object(main, "TUNE_FILE", tf):
                p._migrate_quiet()
                self.assertEqual(p.settings["quiet"], "max_quiet")
                self.assertTrue(p.settings["quiet_migrated"])
                t = main._load_json(tf, {})
                self.assertNotIn("converged", t["7:legion_go_s"])          # графіку заново — на тихому живленні
                self.assertEqual(t["7:legion_go_s"]["level"], 3)
                self.assertTrue(t["8:legion_go_s"]["converged"])           # ручні налаштування гравця — ні
                p.settings["quiet"] = "quiet"
                p._migrate_quiet()                                        # разово
                self.assertEqual(p.settings["quiet"], "quiet")
        self.assertEqual(main.DEFAULT_SETTINGS["quiet"], "max_quiet")
        self.assertIn("quiet_migrated", main.FIRST_RUN_DONE)


class Resolution900(unittest.TestCase):
    def test_quiet_res_rules(self):
        s, g = {"quiet": "max_quiet"}, {"7": {"quiet_res": "1440x900"}, "8": {}}
        ap = {"7", "8"}
        self.assertEqual(C.quiet_res_for("7", s, g, manual="", external=False, applied=ap), "1440x900")  # вимоглива
        self.assertIsNone(C.quiet_res_for("8", s, g, manual="", external=False, applied=ap))  # невимоглива — рідна
        self.assertIsNone(C.quiet_res_for("7", s, g, manual="1280x800", external=False, applied=ap))  # вибір гравця
        self.assertIsNone(C.quiet_res_for("7", s, g, manual="", external={"w": 3840}, applied=ap))   # ТВ — не чіпаємо
        self.assertIsNone(C.quiet_res_for("7", {"quiet": "off"}, g, manual="", external=False, applied=ap))

    def test_res_ok_only_on_big_panel(self):
        p = plugin("max_quiet")
        self.assertTrue(p._quiet_res_ok())
        p.device["tv"] = True
        self.assertFalse(p._quiet_res_ok())
        p.device.pop("tv")
        p.manual_res = True
        self.assertFalse(p._quiet_res_ok())

    def test_render_floor_720p(self):
        lad = AT.ue_ladder()
        low = AT.clamp_render(lad, 900)
        self.assertGreaterEqual(min(int(st["sg.ResolutionQuality"]) for st in low), 80)   # 900 · 0,8 = 720
        self.assertLessEqual(len(low), len(lad))
        uni = AT.clamp_render(AT.unity_ladder(5), 900)
        self.assertTrue(all(st["scale"] >= 80 for st in uni))
        self.assertEqual(len(uni), len({(st["quality"], st["scale"]) for st in uni}))      # без пустих кроків
        self.assertGreaterEqual(min(int(st["sg.ResolutionQuality"]) for st in AT.clamp_render(lad, 1200)), 60)
        a = AT.OptiRatioAdapter.__new__(AT.OptiRatioAdapter)
        a.device = {"res": [1440, 900], "quiet_res": True}
        self.assertTrue(all(900 / float(st["ratio"]) >= 720 for st in a.ladder({})))
        a.device = {"res": [1920, 1200]}
        self.assertEqual([st["ratio"] for st in a.ladder({})], ["1.50", "1.70", "2.00"])  # без тихого — як було

    def test_res_fix_sets_and_returns(self):
        scr = (1920, 1200)
        self.assertEqual(RF.target_for(1920, 1200, scr, quiet=(1440, 900)), (1440, 900))   # перед грою
        self.assertIsNone(RF.target_for(1440, 900, scr, quiet=(1440, 900)))
        self.assertEqual(RF.target_for(1440, 900, scr, quiet_back=(1440, 900)), (1920, 1200))  # після / вимкнено
        self.assertIsNone(RF.target_for(1280, 800, scr, quiet_back=(1440, 900)))           # вибір гравця
        self.assertIsNone(RF.target_for(1920, 1200, scr))                                  # без тихого — як було

    def test_decide_quiet_fail_only_in_quiet(self):
        e = {"level": 3, "history": [{"level": 3, "p10": 45.0}], "quiet_fail": [3],
             "last": {"level": 3, "p10": 45.0}}
        lvl, _ = AT.decide(dict(e, history=list(e["history"])), 40, 12, quiet=True)
        self.assertGreater(lvl, 3)
        lvl2, _ = AT.decide(dict(e, history=list(e["history"])), 40, 12, quiet=False)
        self.assertEqual(lvl2, 3)

    def test_target_40_with_mako(self):
        dev = {"quality_target": 47, "vrr": True}
        s = {"mode": "vrr", "bat_mode": "same", "quiet": "max_quiet", "last_fg_mult": 2}
        self.assertEqual(C.quality_target(s, dev), 40)
        self.assertEqual(C.quality_target(dict(s, quiet="off"), dev), 47)
        self.assertEqual(C.quality_target(dict(s, bat_mode="30"), dev), 30)              # ліміт гравця — ціль


class LogFixes(unittest.TestCase):
    def test_rough_once_per_session(self):
        now = time.time()
        p = plugin("off", now)
        p.tdp_state, p.tdp_cur = "max", 4
        entry = {"level": 0, "converged": True}
        mods = []
        p._tune_entry = lambda appid=None: {"steps": 12, "level": 0, "applied_level": 0}
        p._modify_tune = lambda appid, fn: (fn(entry), mods.append(1), True)[2]
        p.fg_advised, p.fg_rough_done, p.fg_bad = set(), None, 3
        st = {"avg": 30, "low1": 20, "stutters_min": 0, "n": 100}
        with mock.patch.object(main, "_save_json"), self.assertLogs("t", level="INFO") as lg:
            for _ in range(5):
                p._fg_rough(st)
        self.assertEqual(mods, [1])
        self.assertEqual(sum("підбір графіки знову" in m for m in lg.output), 1)
        self.assertEqual(p.fg_bad, 0)
        self.assertEqual(len(p.notes), 1)

    def test_tune_log_text(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            tf = os.path.join(tmp, "tune.json")
            p = plugin("off", now)
            p.tuning, p.sfg = True, 0
            main._save_json(tf, {p._tune_key(): {"applied_level": 3, "level": 3}})
            fr = [40.0 if i % 10 == 0 else 41.0 for i in range(480)]      # ≈24 FPS при цілі 40
            p.sm_clean = [(now - 120 + i * 0.25, f, False, False, 95.0) for i, f in enumerate(fr)]
            with mock.patch.object(main, "TUNE_FILE", tf), self.assertLogs("t", level="INFO") as lg:
                p._record_tune(24.0)
        txt = " ".join(lg.output)
        self.assertIn("середнє нижче цілі", txt)
        self.assertNotIn("середнє тримає", txt)


def windows(p, now, n, fps=40.0):
    """n рівних 12-секундних вікон підбору живлення (справжній _tdp_tick)."""
    for k in range(n):
        t = now + k * 13
        p.tdp_last = 0.0
        p.tdp_samples = [(t - 11 + i, fps) for i in range(12)]
        p._tdp_tick(t)


def descender(now):
    """max_quiet від батареї: справжній _tdp_tick без потоку io й телеметрії."""
    p = plugin("max_quiet", now)
    p.phase = "manual"
    p._vrr = lambda: False
    p._thermal_tick = lambda now: None
    p._tdp_watts_record = lambda: None
    p._smooth_power = lambda: "good"
    p._run_io = lambda fn: None
    p.tdp_check_t = now + 10 ** 6
    p.mult = 1
    p.sfg = 0
    p.sm_power_t = now - 1000
    return p


class ReviewC1HoldOnly(unittest.TestCase):
    """С1: знімок low-power з турбо «enabled» — це сходинка 0, стеля гравця не піднімає."""

    def test_low_power_snapshot_with_boost_enabled(self):
        p = plugin("max_quiet")
        p.pw.snap = {"profile": "low-power", "boost": "enabled"}
        self.assertEqual(p._tdp_current_index(), 0)                # справжній _tdp_current_index
        p.pw.snap = {"profile": "balanced", "boost": "enabled"}
        self.assertEqual(p._tdp_current_index(), 2)                # турбо-двійник є — турбо порівнюємо
        p.pw.snap = {"profile": "custom", "boost": "enabled"}
        self.assertIsNone(p._tdp_current_index())

    def test_charger_low_power_player_not_raised(self):
        p = plugin("max_quiet")
        p.settings.update(stable_mode=False, auto_tdp="battery")
        p.ac = True                                                # зарядка: живленням не керуємо
        p._run_io = lambda fn: fn()
        p._on_loop = lambda fn: fn()
        p.pw.snap = {"profile": "low-power", "boost": "enabled"}
        p._tdp_begin()
        self.assertEqual((p.sets, p.tdp_state), ([], "off"))       # не 15 Вт — лишився low-power гравця

    def test_ceiling_only_lowers(self):
        p = plugin("max_quiet")
        p.settings.update(stable_mode=False, auto_tdp="battery")
        p.ac = True
        p._run_io = lambda fn: fn()
        p._on_loop = lambda fn: fn()
        p.pw.snap = {"profile": "custom", "boost": "enabled"}      # невідомий профіль — не чіпаємо
        p._tdp_begin()
        self.assertEqual(p.sets, [])
        p._quiet_hold_pending = False
        p.pw.snap = {"profile": "performance", "boost": "enabled"}
        p._tdp_begin()
        self.assertEqual((p.sets[-1][0], p.tdp_state), (1, "max"))  # вище стелі — знижуємо до неї

    def test_tuning_on_charger_measures_at_quiet_level(self):
        p = plugin("max_quiet")
        p.settings.update(stable_mode=False, auto_tdp="battery")
        p.ac, p.tuning = True, True
        p._vrr = lambda: False
        with mock.patch.object(main, "_save_json"):
            p._tdp_begin()
        self.assertEqual((p.tdp_state, p.sets[-1][0]), ("max", 1))   # підбір графіки — на рівні тихого режиму
        q = plugin("max_quiet")
        q.settings.update(stable_mode=False, auto_tdp="battery")
        q.ac, q.tuning = True, True
        q._vrr = lambda: True                                        # VRR — профіль гравця, як раніше
        q._run_io = lambda fn: None
        q._tdp_begin()
        self.assertEqual((q.sets, q.tdp_state), ([], "off"))


class ReviewC2ProbeDescent(unittest.TestCase):
    """С2: пара підбору графіки (15 Вт) — пробна; наступний запуск спускається нижче."""

    def test_light_game_reaches_low_power(self):
        now = time.time()
        t = plugin("max_quiet", now)
        t.tuning = True
        with mock.patch.object(main, "_save_json"):
            t._tdp_begin()                                         # сесія підбору графіки
        self.assertTrue(t.games["7"]["quiet_pair"]["probe"])
        p = descender(now)
        p.games = t.games
        self.assertEqual(p._tdp_wanted(), "auto")
        with mock.patch.object(main, "_save_json"):
            p._tdp_begin()
            self.assertEqual((p.tdp_state, p.sets[-1][0]), ("descending", 1))
            windows(p, now, 3)                                     # 3 рівні вікна — сходинка нижче
            self.assertEqual(p.tdp_cur, 0)
            windows(p, now + 100, 3)
        self.assertEqual(p.tdp_state, "settled")
        pair = p.games["7"]["quiet_pair"]
        self.assertEqual(pair["pw"], "p:low-power:n")              # легка гра — «Тихий»
        self.assertNotIn("probe", pair)

    def test_checked_pair_does_not_descend(self):
        p = descender(time.time())
        p.games["7"] = {"quiet_pair": {"pw": "p:balanced:n", "lvl": 3, "dev": "legion_go_s"}}
        p._tdp_begin()
        self.assertEqual(p.tdp_state, "settled")

    def test_failed_descent_returns_up_without_quiet_fail(self):
        p = plugin("max_quiet")
        p.games["7"] = {"quiet_pair": {"pw": "p:balanced:n", "lvl": 3, "dev": "legion_go_s", "probe": True}}
        p.tdp_state, p.tdp_cur, p.quiet_gfx_can = "descending", 0, True
        marks = []
        p._quiet_mark = lambda kind, detail: marks.append(kind)
        with mock.patch.object(main, "_save_json"):
            self.assertTrue(p._tdp_rescue())
        self.assertEqual(marks, [])                                # графіку не знижуємо
        self.assertEqual((p.sets[-1][0], p.tdp_state), (1, "settled"))
        self.assertFalse(p.quiet_temp)
        self.assertEqual(p.games["7"]["quiet_pair"]["pw"], "p:balanced:n")
        self.assertNotIn("probe", p.games["7"]["quiet_pair"])     # перевірено: наступного разу — без спуску


class ReviewC3QuietFailCleared(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.tf = os.path.join(self.tmp, "tune.json")
        for pt in (mock.patch.object(main, "TUNE_FILE", self.tf),
                   mock.patch.object(main, "GAMES_FILE", os.path.join(self.tmp, "games.json")),
                   mock.patch.object(main, "CFG_DIR", self.tmp)):
            pt.start()
            self.addCleanup(pt.stop)
        main._save_json(self.tf, {"7:legion_go_s": {"level": 5, "steps": 12, "applied_level": 5, "converged": True,
                                                    "quiet_fail": [4, 5], "quiet_hot": 2},
                                  "8:legion_go_s": {"level": 2, "converged": True, "quiet_fail": [2]}})

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_retune(self):
        import asyncio
        p = plugin("max_quiet")
        p.device["start_level"] = 4
        p.appid = None
        self.assertTrue(asyncio.run(p.retune("7"))["ok"])
        e = main._load_json(self.tf, {})["7:legion_go_s"]
        self.assertNotIn("quiet_fail", e)
        self.assertNotIn("quiet_hot", e)

    def test_set_game_resolution(self):
        import asyncio
        p = plugin("max_quiet")
        asyncio.run(p.set_game_resolution(7, "1280x800"))
        self.assertNotIn("quiet_fail", main._load_json(self.tf, {})["7:legion_go_s"])

    def test_ladder_change(self):
        e = {"ladder_sig": "12:False:hh2:[1920, 1200]:gpu", "quiet_fail": [3], "history": [1]}
        AT.ladder_reset(e, "10:False:hh2:[1440, 900]:gpu")
        self.assertNotIn("quiet_fail", e)
        e2 = {"ladder_sig": "s", "quiet_fail": [3]}
        AT.ladder_reset(e2, "s")
        self.assertEqual(e2["quiet_fail"], [3])                    # драбина та сама — позначки лишаються

    def test_mode_change_clears_all(self):
        p = plugin("max_quiet")
        p.phase = "idle"
        p._run_io = lambda fn: fn()                                # у потоці io
        p._after_setting("quiet", "quiet")
        t = main._load_json(self.tf, {})
        for k in ("7:legion_go_s", "8:legion_go_s"):
            self.assertNotIn("quiet_fail", t[k])
            self.assertNotIn("converged", t[k])
        self.assertNotIn("quiet_hot", t["7:legion_go_s"])
        self.assertEqual(t["7:legion_go_s"]["level"], 5)


class ReviewC4Migration(unittest.TestCase):
    def test_eco_trial_cancelled_and_lowres_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            sf, tf, gf = (os.path.join(tmp, n) for n in ("s.json", "t.json", "g.json"))
            main._save_json(tf, {"7:legion_go_s": {"applied_level": 6, "level": 6, "eco_min": 6, "converged": True},
                                 "9:legion_go_s": {"applied_level": 3, "level": 3, "track": "lowres"}})
            main._save_json(gf, {"7": {"eco": {"state": "trial", "from_level": 4, "to_level": 6,
                                               "from_tdp": {"legion_go_s:bat:40": "p:performance:n"}},
                                       "tdp": {"legion_go_s:ac:40": "p:performance:b"}},
                                 "8": {"eco": {"state": "kept", "from_level": 1}}})
            p = main.Plugin.__new__(main.Plugin)
            p.settings = {**main.DEFAULT_SETTINGS, "quiet": "off"}
            with mock.patch.object(main, "SETTINGS_FILE", sf), mock.patch.object(main, "TUNE_FILE", tf), \
                    mock.patch.object(main, "GAMES_FILE", gf):
                p._migrate_quiet()
            g, t = main._load_json(gf, {}), main._load_json(tf, {})
        self.assertNotIn("eco", g["7"])
        self.assertEqual(g["7"]["tdp"], {"legion_go_s:ac:40": "p:performance:b",
                                         "legion_go_s:bat:40": "p:performance:n"})   # живлення як до економу
        self.assertEqual(g["8"]["eco"]["state"], "kept")           # підтверджений економ — не чіпаємо
        self.assertEqual(t["7:legion_go_s"]["level"], 4)
        self.assertNotIn("eco_min", t["7:legion_go_s"])
        self.assertNotIn("track", t["9:legion_go_s"])

    def test_eco_trial_resets_quiet_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            tf = os.path.join(tmp, "t.json")
            main._save_json(tf, {"7:legion_go_s": {"level": 2, "steps": 12}})
            p = plugin("max_quiet")
            p.games = {"7": {"quiet_pair": {"pw": "p:balanced:n", "dev": "legion_go_s"}}}
            with mock.patch.object(main, "TUNE_FILE", tf), mock.patch.object(main, "GAMES_FILE",
                                                                             os.path.join(tmp, "g.json")):
                p._eco_trial("7", {"steps": 1})
        self.assertNotIn("quiet_pair", p.games["7"])


class ReviewC5RevertAll(unittest.TestCase):
    def test_quiet_res_reverted_before_drop(self):
        import intro as IN
        import ue_tweaks as UE
        with tempfile.TemporaryDirectory() as tmp:
            gf = os.path.join(tmp, "games.json")
            main._save_json(gf, {"7": {"quiet_res": "1440x900"}, "8": {"base": 40}})
            seen = []

            def fake_run(a, args, log=print, restore=False, final=False, **k):
                seen.append((a, restore, final, main._load_json(gf, {})[a].get("quiet_res")))
                return 1
            p = plugin("max_quiet")
            p.appid = None
            p.games = {"7": {"quiet_res": "1440x900"}}
            p._detect_game = lambda: None
            p._on_loop = lambda fn: fn()
            pts = [mock.patch.object(main.H, "game_file", lambda a: os.path.join(tmp, "hlx", f"{a}.json")),
                   mock.patch.object(UE, "STATE_FILE", os.path.join(tmp, "ue.json")),
                   mock.patch.object(UE, "UNITY_STATE", os.path.join(tmp, "unity.json")),
                   mock.patch.object(IN, "STATE_FILE", os.path.join(tmp, "intro.json")),
                   mock.patch.object(main, "TUNE_FILE", os.path.join(tmp, "tune.json")),
                   mock.patch.object(main, "GAMES_FILE", gf),
                   mock.patch.object(main, "MAKO_CAP_FILE", os.path.join(tmp, "mako.json")),
                   mock.patch.object(RF, "run", fake_run)]
            for pt in pts:
                pt.start()
            try:
                r = p._revert_all_sync()
            finally:
                for pt in pts:
                    pt.stop()
            self.assertTrue(r["ok"], r)
            self.assertEqual(seen, [("7", True, True, "1440x900")])  # відкат — поки quiet_res ще в games.json
            self.assertNotIn("quiet_res", main._load_json(gf, {})["7"])
        self.assertNotIn("quiet_res", p.games["7"])
        self.assertIn("autofps_quiet_res", p.emits)


class ReviewResFix(unittest.TestCase):
    """Середні (1), (2), (4): res_fix і 1440×900 — лише замість більшої, без відкату поки діє, лише наша."""
    REG = ('[Software\\\\Game\\\\Graphics] 1\n'
           '"FullscreenWidth"=dword:{w:08x}\n'
           '"FullscreenHeight"=dword:{h:08x}\n')

    def setUp(self):
        import shutil
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.drm = os.path.join(self.tmp, "drm")
        for name, st, mode in (("card0-eDP-1", "connected", "1920x1200"), ("card0-DP-2", "disconnected", "")):
            os.makedirs(os.path.join(self.drm, name))
            with open(os.path.join(self.drm, name, "status"), "w") as f:
                f.write(st)
            with open(os.path.join(self.drm, name, "modes"), "w") as f:
                f.write(mode)
        self.compat = os.path.join(self.tmp, "compat")
        os.makedirs(os.path.join(self.compat, "pfx"))
        self.cfg = os.path.join(self.tmp, "cfg")
        os.makedirs(self.cfg)
        self.files = {n: os.path.join(self.cfg, n) for n in ("settings.json", "games.json", "steam.json")}
        C.save_json(self.files["settings.json"], {"quiet": "max_quiet"})
        self.games({"7": {"quiet_res": "1440x900"}})
        C.save_json(self.files["steam.json"], ["7"])
        for pt in (mock.patch.object(C, "CFG_DIR", self.cfg),
                   mock.patch.object(C, "SETTINGS_FILE", self.files["settings.json"]),
                   mock.patch.object(C, "GAMES_FILE", self.files["games.json"]),
                   mock.patch.object(C, "QUIET_STEAM_FILE", self.files["steam.json"]),
                   mock.patch.object(RF, "QUIET_MARK", os.path.join(self.cfg, "mark.json"))):
            pt.start()
            self.addCleanup(pt.stop)

    def games(self, g):
        C.save_json(self.files["games.json"], g)

    def reg(self, w=None, h=None):
        p = os.path.join(self.compat, "pfx", "user.reg")
        if w:
            with open(p, "w", encoding="utf-8") as f:
                f.write(self.REG.format(w=w, h=h))
        with open(p, encoding="utf-8") as f:
            txt = f.read()
        import re
        return tuple(int(x, 16) for x in re.findall(r"dword:([0-9a-f]{8})", txt))

    def run_rf(self, restore=False, final=False):
        RF.run("7", [], drm=self.drm, compat=self.compat, log=lambda m: None, restore=restore, final=final)

    def test_only_replaces_bigger(self):
        self.assertIsNone(RF.target_for(1280, 800, (1920, 1200), quiet=(1440, 900)))   # 1280×800 гравця
        self.assertEqual(RF.target_for(1680, 1050, (1920, 1200), quiet=(1440, 900)), (1440, 900))

    def test_session_keeps_900p_while_active_and_reverts_only_ours(self):
        self.reg(1920, 1200)
        self.run_rf()
        self.assertEqual(self.reg(), (1440, 900))
        self.run_rf(restore=True)                                  # після сесії — тихий режим ще діє
        self.assertEqual(self.reg(), (1440, 900))
        self.games({"7": {"quiet_res": "1440x900", "quiet": "off"}})   # вимкнено для гри
        self.run_rf(restore=True)
        self.assertEqual(self.reg(), (1920, 1200))                 # наше 1440×900 — назад
        self.reg(1440, 900)                                        # тепер 1440×900 вибрав сам гравець
        self.run_rf(restore=True)
        self.run_rf()
        self.assertEqual(self.reg(), (1440, 900))                  # не наше — не стираємо

    def test_player_resolution_in_resolution_json_kept(self):
        self.reg(1920, 1200)
        self.run_rf()
        C.save_json(os.path.join(self.cfg, "resolution.json"), {"7": "1440x900"})
        self.run_rf(restore=True, final=True)
        self.assertEqual(self.reg(), (1440, 900))

    def test_revert_all_final(self):
        self.reg(1920, 1200)
        self.run_rf()
        self.run_rf(restore=True, final=True)                      # «Повернути все» — навіть коли діє
        self.assertEqual(self.reg(), (1920, 1200))

    def test_steam_override_not_ours(self):
        C.save_json(self.files["steam.json"], [])                  # у Steam своя роздільність гравця
        self.assertIsNone(C.quiet_res_for("7", external=False))
        self.reg(1920, 1200)
        self.run_rf()
        self.assertEqual(self.reg(), (1920, 1200))


class ReviewMedium(unittest.TestCase):
    def test_native_choice_turns_900p_off(self):
        import asyncio
        with tempfile.TemporaryDirectory() as tmp:
            p = plugin("max_quiet")
            p.games = {"7": {"quiet_res": "1440x900", "quiet_pair": {"pw": "p:balanced:n"}}}
            with mock.patch.object(main, "TUNE_FILE", os.path.join(tmp, "t.json")), \
                    mock.patch.object(main, "GAMES_FILE", os.path.join(tmp, "g.json")), \
                    mock.patch.object(main, "CFG_DIR", tmp):
                asyncio.run(p.set_game_resolution(7, "Default"))
        self.assertTrue(p.games["7"]["quiet_res_off"])
        self.assertNotIn("quiet_res", p.games["7"])
        self.assertFalse(p._quiet_res_ok())                        # більше не пропонуємо 1440×900
        self.assertIsNone(C.quiet_res_for("7", p.settings, {"7": {"quiet_res": "1440x900", "quiet_res_off": True}},
                                          manual="", external=False, applied=True))
        p._level_key = lambda: "7"
        p.native_p10, p._fg_next = 40.0, (lambda appid, m: None)
        with mock.patch.object(main, "_save_json"):
            p._remember()
        self.assertTrue(p.games["7"]["quiet_res_off"])             # _remember не губить вибір гравця

    def test_steam_applied_reported_by_ui(self):
        import asyncio
        p = plugin("max_quiet")
        p.games = {"7": {"quiet_res": "1440x900"}, "8": {"quiet_res": "1440x900"}}
        saved = []
        p._run_io = lambda fn: fn()
        with mock.patch.object(main, "_save_json", lambda path, data: saved.append((path, data))):
            self.assertTrue(asyncio.run(p.quiet_res_applied(["7"])))
        self.assertEqual(saved, [(C.QUIET_STEAM_FILE, ["7"])])
        self.assertTrue(p._quiet_res_active())
        p.appid = "8"
        self.assertFalse(p._quiet_res_active())                    # гравець має в Steam свою — не 900p
        with mock.patch.object(main, "_load_json", lambda path, d: {}):
            self.assertEqual(set(p._quiet_res_map(external=False)), {"7", "8"})   # що поставити — усім

    def test_tune_tick_smooth_since_power_step(self):
        now = time.time()
        p = plugin("max_quiet", now)
        p.tuning, p.tdp_state, p.tdp_cur = True, "max", 1
        p.tm_saved_n, p.tm_gpu = 6, [97.0] * 5
        p.game_started, p.sm_power_t = now - 600, now - 30
        p._tune_entry = lambda appid=None: {"steps": 12, "level": 3, "applied_level": 3}
        since = []
        p._smooth = lambda t, span=None: (since.append(t), {})[1]
        p._quiet_tune_tick(41.0)
        self.assertEqual(since, [now - 30])                        # плавність — з останньої зміни живлення

    def test_hot_marks_capped_per_game(self):
        entry = {"steps": 12, "level": 3, "applied_level": 3, "quiet_hot": 1}
        p = plugin("max_quiet")
        p._run_io = lambda fn: fn()
        p._on_loop = lambda fn: fn()
        p._tune_entry = lambda appid=None: entry
        p._modify_tune = lambda appid, fn: (fn(entry), True)[1]
        p._fg_advise = lambda *a: None
        p.games["7"] = {"quiet_res": "1440x900"}
        p._quiet_mark("hot", "APU 79 °C")
        self.assertEqual((entry["quiet_fail"], entry["quiet_hot"]), ([3], 2))
        entry.update(level=4, applied_level=4)
        p.quiet_marked = set()
        p._quiet_mark("hot", "APU 79 °C")
        self.assertEqual((entry["quiet_fail"], entry["quiet_hot"]), ([3], 2))   # третьої позначки немає
        p.quiet_marked, p.quiet_next = set(), None              # наступний запуск (0.95: одна зміна за запуск)
        p._quiet_mark("fps", "не тримає")                          # FPS — без ліміту
        self.assertEqual(entry["quiet_fail"], [3, 4])

    def test_hot_mark_in_tuning_counted_once(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            tf = os.path.join(tmp, "tune.json")
            p = plugin("max_quiet", now)
            p.tuning, p.sfg, p.quiet_tune_mark = True, 0, "hot"
            main._save_json(tf, {p._tune_key(): {"applied_level": 3, "level": 3}})
            with mock.patch.object(main, "TUNE_FILE", tf):
                p._record_tune(41.0)
                p._record_tune(41.0)                               # замір щохвилини — рахуємо раз
                e = main._load_json(tf, {})[p._tune_key()]
                self.assertEqual((e["quiet_fail"], e["quiet_hot"]), ([3], 1))
                main._save_json(tf, {p._tune_key(): {"applied_level": 5, "level": 5, "quiet_hot": 2}})
                p._record_tune(41.0)
                self.assertNotIn("quiet_fail", main._load_json(tf, {})[p._tune_key()])


class ReviewMinor(unittest.TestCase):
    def test_target_40_only_quiet_vrr_handheld(self):
        dev = {"quality_target": 47, "vrr": True}
        s = {"mode": "vrr", "bat_mode": "same", "quiet": "max_quiet", "last_fg_mult": 2}
        self.assertEqual(C.quality_target(s, dev), 40)
        self.assertEqual(C.quality_target(s, dev, {"quiet": "off"}), 47)            # тихий режим вимкнено для гри
        self.assertEqual(C.quality_target(s, dict(dev, tv=True)), 47)               # телевізор
        self.assertEqual(C.quality_target(dict(s, display_vrr=False), dev), 47)     # без VRR

    def test_no_broken_continuations(self):
        import re
        for path in (os.path.join(ROOT, "main.py"), os.path.join(ROOT, "defaults", "bin", "autofps_common.py")):
            with open(path, encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    self.assertIsNone(re.search(r"\S {8,}(and|or) ", line), f"{path}:{n} злиплий перенос рядка")


if __name__ == "__main__":
    unittest.main()
