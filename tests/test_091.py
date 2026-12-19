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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
d = types.ModuleType("decky")
d.logger = logging.getLogger("t")
d.DECKY_USER_HOME = os.path.expanduser("~")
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
        self.assertNotIn("quiet_res", q.games["7"])           # графіка під нову сходинку — від рідної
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
        self.assertIsNone(C.quiet_res_for("7", p.settings, p.games, manual="", external=False))
        p.games["7"].pop("quiet")
        self.assertEqual(C.quiet_res_for("7", p.settings, p.games, manual="", external=False), "1440x900")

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
        self.assertEqual(C.quiet_res_for("7", s, g, manual="", external=False), "1440x900")   # вимоглива
        self.assertIsNone(C.quiet_res_for("8", s, g, manual="", external=False))             # невимоглива — рідна
        self.assertIsNone(C.quiet_res_for("7", s, g, manual="1280x800", external=False))     # вибір гравця
        self.assertIsNone(C.quiet_res_for("7", s, g, manual="", external={"w": 3840}))      # ТВ — не чіпаємо
        self.assertIsNone(C.quiet_res_for("7", {"quiet": "off"}, g, manual="", external=False))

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


if __name__ == "__main__":
    unittest.main()
