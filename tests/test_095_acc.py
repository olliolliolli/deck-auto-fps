"""0.95: точність рішень. Позначка зниження знімається чистою сесією і підтверджується лише двома сесіями
поспіль; проба вгору — на найвищому дозволеному живленні, гірший результат не зберігається, у max_quiet
проби немає; «налаштування не впливають» — лише за справжніми замірами (≥ 2 на сходинці, GPU < 80 %);
перегрів під час підбору графіки — вікна не рахуються, «max» повертається; сходинки живлення — за ватами
APU (і на зарядці); підпис spl — лише з custom і правильним порядком; фактична роздільність з OptiScaler.log;
умови замірів графіки в history і фільтр за ними."""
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
import autofps_common as C  # noqa: E402
import autotune as AT  # noqa: E402
import hlx as H  # noqa: E402
import power as P  # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures", "optiscaler_rc.log")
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


def plugin(quiet="off", now=None):
    now = now or time.time()
    p = main.Plugin.__new__(main.Plugin)
    p.settings = {"mode": "auto", "power_profiles": False, "stable_mode": True, "auto_tdp": "battery",
                  "autotune": True, "quiet": quiet, "headroom": 1.0, "drop_ratio": 0.88}
    p.device = {"id": "legion_go_s", "vrr": True, "tiers": [30, 40, 47, 60, 90, 120], "max_hz": 120,
                "res": [1920, 1200], "quality_target": 40}
    p.ac, p.appid, p.base, p.mult, p.sfg = False, "7", 60, 1, 0
    p.phase, p.phase_t, p.game_started = "locked", now - 600, now - 600
    p.games, p.events, p.notes, p.sets, p.locks = {}, [], [], [], []
    p.quiet_steam = set()
    p._notify = lambda t, b: p.notes.append((t, b))
    p._emit = lambda name, *a: None
    p._apply = lambda: None
    p.io, p.loop = None, None
    p.pw = FakePw()
    p.tdp_state, p.tdp_cur, p.tdp_orig, p.tdp_last, p.tdp_floor, p.tdp_key = "off", None, None, 0.0, -1, "k"
    p.tdp_samples, p.tdp_good, p.tdp_bad, p.tdp_edge, p.tdp_ref = [], 0, 0, 0, None
    p.hot, p.power_user, p.tuning, p.thermal_owned = False, False, False, False
    p.gpu_state, p.gpu_cur, p.boost_variant = "off", None, None
    p.game_bound, p.quiet_turbo, p.quiet_ceil, p.qt_hot_since, p.qt_cool_since = None, False, None, 0.0, 0.0
    p.quiet_res_on, p.manual_res, p.tune_level = False, False, 3
    p.session_drops, p.sess_win, p.up_tries, p.last_probe, p.idle_windows = 0, [], 0, 0.0, 0
    p.up_sess_done, p.probe_from, p.native_p10 = False, None, 0.0
    p.thermal_from, p.tdp_change_t, p.energy_last, p.telemetry = None, 0.0, None, {}
    p.qres, p.qres_t, p.qres_busy, p.quiet_res_verified = None, 0.0, False, None
    p.tm_capped, p.spl_w = False, {}

    def tdp_set(i, why=""):
        p.sets.append((i, why))
        p.tdp_cur = i
    p._tdp_set = tdp_set
    p._tdp_restore = lambda: None
    p._lock = lambda base, mult, now, why, detail="", save=True: p.locks.append((base, mult, save))
    return p


def session(p, started, played_s=0, drops=0):
    p.game_started, p.session_drops = float(started), drops
    p.sess_win = [(60, 55, None)] * (played_s // 10)


# ------------------------------------------------------------------ 1. позначка зниження

class DropPending(unittest.TestCase):
    def setUp(self):
        s = mock.patch.object(main, "_save_json")
        s.start()
        self.addCleanup(s.stop)

    def test_clean_session_clears_mark(self):
        p = plugin()
        session(p, 1000)
        p._step_down(1100, 30.0)
        self.assertEqual(p.locks[-1], (47, 1, False))           # перша сесія — не зберігаємо
        self.assertEqual(p.games["7"]["drop_pending"]["seq"], 1)
        p.sess_win = [(40, 35, None)] * 30
        p._level_session_end()
        self.assertEqual(p.games["7"]["drop_seq"], 1)
        # сесія 2: 10+ хв гри без зниження — позначку знято
        session(p, 2000, played_s=900)
        p._level_session_end()
        self.assertNotIn("drop_pending", p.games["7"])
        # сесія 3: падіння — знову лише позначка, не збереження
        session(p, 3000)
        p.base = 60
        p._step_down(3100, 30.0)
        self.assertEqual(p.locks[-1], (47, 1, False))

    def test_two_sessions_in_a_row_confirm(self):
        p = plugin()
        session(p, 1000)
        p._step_down(1100, 30.0)
        p._level_session_end()
        session(p, 2000, played_s=120)                         # коротка сесія без зниження — не чиста
        p._level_session_end()
        self.assertIn("drop_pending", p.games["7"])
        session(p, 3000)
        p.base = 60
        p._step_down(3100, 30.0)
        self.assertEqual(p.locks[-1], (47, 1, True))            # дві сесії поспіль (коротка не рахується)
        self.assertNotIn("drop_pending", p.games["7"])

    def test_clean_session_between_breaks_chain(self):
        p = plugin()
        # чиста сесія між падіннями зарахована (drop_seq 2), а позначка з сесії 1 лишилась — не підтвердження
        p.games["7"] = {"drop_pending": {"base": 47, "session": 1000, "seq": 1}, "drop_seq": 2}
        session(p, 3000)
        p._step_down(3100, 30.0)
        self.assertEqual(p.locks[-1], (47, 1, False))
        self.assertEqual(p.games["7"]["drop_pending"]["seq"], 3)

    def test_legacy_mark_without_seq_not_confirmation(self):
        p = plugin()
        p.games["7"] = {"drop_pending": {"base": 47, "session": 5}}  # до 0.95: висіла вічно
        session(p, 3000)
        p._step_down(3100, 30.0)
        self.assertEqual(p.locks[-1], (47, 1, False))

    def test_same_session_twice_not_confirmation(self):
        p = plugin()
        session(p, 1000)
        p._step_down(1100, 30.0)
        p.base, p.session_drops = 60, 0
        p._step_down(1200, 30.0)
        self.assertFalse(p.locks[-1][2])


# ------------------------------------------------------------------ 2. шлях угору

class ProbeUp(unittest.TestCase):
    def setUp(self):
        s = mock.patch.object(main, "_save_json")
        s.start()
        self.addCleanup(s.stop)

    def test_probe_on_highest_allowed_power(self):
        for quiet, top in (("off", 4), ("quiet", 3)):
            p = plugin(quiet)
            p.tdp_state, p.tdp_cur, p.tdp_orig = "settled", 1, {}  # спуск живлення тримав «Збалансований»
            p._start_probe(time.time(), upgrade=True)
            self.assertEqual(p.sets[-1][0], top, quiet)
            self.assertEqual(p.tdp_state, "max")
            self.assertEqual(p.probe_from, (60, 1, 0.0))

    def test_probe_respects_thermal_ceiling_and_hot(self):
        p = plugin("quiet")
        p.tdp_state, p.tdp_cur, p.tdp_orig, p.quiet_ceil = "settled", 0, {}, 1
        p._start_probe(time.time(), upgrade=True)
        self.assertEqual(p.sets[-1][0], 1)                      # температурна стеля тихого режиму
        q = plugin()
        q.tdp_state, q.tdp_cur, q.tdp_orig, q.hot = "settled", 1, {}, True
        q._start_probe(time.time(), upgrade=True)
        self.assertEqual(q.sets, [])                            # гаряче — живлення не піднімаємо

    def test_lower_result_not_saved(self):
        p = plugin()
        p.probe_from, p.native_p10 = (60, 1, 70.0), 44.0
        self.assertIsNone(p._probe_up_keep(40, 1, time.time()))
        self.assertEqual(p.locks, [(60, 1, False)])             # рівень той самий, не зберігаємо
        self.assertEqual(p.native_p10, 70.0)                    # у пам'ять — замір, на якому рівень обрано
        p.probe_from = (60, 1, 70.0)
        self.assertIsNone(p._probe_up_keep(60, 1, time.time()))
        p.probe_from = (60, 1, 70.0)
        self.assertEqual(p._probe_up_keep(90, 1, time.time()), 90)

    def test_quiet_not_above_target(self):
        p = plugin("quiet")
        p.settings["mode"], p.base = "40", 40                   # ціль 40
        p.probe_from, p.native_p10 = (40, 1, 50.0), 95.0
        self.assertIsNone(p._probe_up_keep(90, 1, time.time()))
        self.assertIsNone(p._up_next())                         # вище цілі не пробуємо зовсім

    def test_max_quiet_no_probe_up(self):
        now = time.time()
        p = plugin("max_quiet")
        p.base, p.mult, p.sfg = 40, 2, 2
        p.games["7@max_quiet"] = {"up_n": 9}
        p.phase_t, p.native_p10 = now - 5000, 90.0
        self.assertIsNone(p._up_next())
        self.assertIsNone(p._up_due(now))

    def test_every_n_sessions_with_mako(self):
        now = time.time()
        p = plugin()
        p.base, p.mult, p.sfg = 30, 2, 2
        p.phase_t = now - 200
        self.assertIsNone(p._up_due(now))
        for _ in range(3):
            session(p, now - 1000, played_s=400)
            p._level_session_end()
        self.assertEqual(p.games["7"]["up_n"], 3)
        self.assertIn("сесії", p._up_due(now))
        self.assertEqual(p._up_next(), 40)                      # 40 × 2 = 80 ≤ 120
        p.up_sess_done = True
        self.assertIsNone(p._up_due(now))                       # раз на сесію

    def test_timer_needs_room(self):
        now = time.time()
        p = plugin()
        p.base, p.phase_t = 60, now - 1000
        p.native_p10 = 70.0
        self.assertIsNone(p._up_due(now))                       # 70 < 90 — запасу не було
        p.native_p10 = 92.0
        self.assertIn("запас", p._up_due(now))
        p.tuning = True
        self.assertIsNone(p._up_due(now))                       # під час підбору графіки — ні


# ------------------------------------------------------------------ 3. «налаштування не впливають»

def _rec(level, p10, gpu=60, capped=False):
    return {"level": level, "p10": p10, "gpu": gpu, "capped": capped}


class Ineffective(unittest.TestCase):
    def test_two_single_points_not_enough(self):
        e = {"level": 3, "history": [_rec(0, 40.0)], "last": dict(_rec(3, 40.5), target=60)}
        AT.decide(e, 60, 12)
        self.assertNotIn("ineffective", e)
        self.assertNotIn("cpu_tried", e)

    def test_busy_gpu_or_capped_not_flat(self):
        for kw in ({"gpu": 85}, {"capped": True}, {"gpu": None}):
            e = {"level": 3, "history": [_rec(0, 40.0, **kw), _rec(0, 40.2, **kw), _rec(3, 40.1, **kw)],
                 "last": dict(_rec(3, 40.3, **kw), target=60)}
            AT.decide(e, 60, 12)
            self.assertNotIn("cpu_tried", e, kw)
            self.assertNotIn("ineffective", e, kw)

    def test_legacy_records_without_flags_not_flat(self):
        e = {"level": 3, "history": [{"level": 0, "p10": 40}, {"level": 0, "p10": 40}, {"level": 3, "p10": 40}],
             "last": {"level": 3, "p10": 40.2}}
        AT.decide(e, 60, 12)
        self.assertNotIn("cpu_tried", e)

    def test_real_flat_points_cpu_then_ineffective(self):
        e = {"level": 3, "history": [_rec(0, 40.0), _rec(0, 40.4), _rec(3, 40.1)],
             "last": dict(_rec(3, 40.3), target=60)}
        _l, note = AT.decide(e, 60, 12)
        self.assertTrue(e.get("cpu_tried"))
        self.assertIn("процесор", note)
        e["last"] = dict(_rec(3, 40.2), target=60)
        AT.decide(e, 60, 12)
        self.assertTrue(e.get("ineffective"))

    def test_retest_after_n_runs(self):
        e = {"ineffective": True, "converged": True, "history": [_rec(0, 40)], "level": 3}
        for _ in range(AT.INEFFECTIVE_RETEST - 1):
            self.assertFalse(AT.ineffective_retest(e))
        self.assertTrue(AT.ineffective_retest(e))
        self.assertNotIn("ineffective", e)
        self.assertNotIn("history", e)
        self.assertEqual(e["level"], 3)
        self.assertFalse(AT.ineffective_retest({"level": 1}))


# ------------------------------------------------------------------ 4. перегрів під час підбору графіки

class ThermalTuning(unittest.TestCase):
    def tick(self, p, now, temp):
        p.thermal_t = 0
        with mock.patch.object(main.P, "telemetry", return_value={"temp": temp}):
            p._thermal_tick(now)

    def test_hot_pauses_windows_and_max_returns(self):
        p = plugin()
        p.tuning, p.tdp_state, p.tdp_cur, p.tdp_orig = True, "max", 4, {}
        self.tick(p, 1000, 92)
        self.tick(p, 1031, 92)
        self.assertTrue(p.hot)
        self.assertEqual(p.tdp_state, "settled")
        self.assertEqual(p.tdp_cur, 3)
        self.assertEqual(p.thermal_from, ("max", 4))
        self.assertTrue(p._tm_paused(1035))
        self.tick(p, 1040, 70)
        self.tick(p, 1161, 70)                                 # 2 хв холодно — охололо
        self.assertFalse(p.hot)
        self.assertEqual(p.tdp_state, "max")
        self.assertEqual(p.tdp_cur, 4)
        self.assertIsNone(p.thermal_from)

    def test_windows_skipped_after_power_change_and_hot_throttle(self):
        now = time.time()
        p = plugin()
        p.tdp_change_t = now - 5
        self.assertTrue(p._tm_paused(now))
        p.tdp_change_t = now - 30
        self.assertFalse(p._tm_paused(now))
        p.energy_last = {"throttle": "hot", "t": now - 3}
        self.assertTrue(p._tm_paused(now))
        p.energy_last = {"throttle": "power", "t": now - 3}
        self.assertFalse(p._tm_paused(now))

    def test_tm_tick_does_not_count_hot_windows(self):
        now = time.time()
        p = plugin()
        p.tuning, p.calib, p.phase = True, None, "locked"
        p._just_resumed = lambda now: False
        p.tm_t, p.tm_windows, p.tm_over, p.tm_saved_n, p.tm_pending = 0.0, [], [], 0, None
        p.hot = True
        p.tm_raw = [(now, 50.0, 95.0)] * 30
        p._tm_tick(now)
        self.assertEqual(p.tm_windows, [])
        p.hot = False
        p.tm_t, p.tm_raw = 0.0, [(now, 50.0, 95.0)] * 30
        p._tm_tick(now)
        self.assertEqual(len(p.tm_windows), 1)

    def test_no_tdp_save_during_tuning(self):
        p = plugin()
        p.tuning, p.tdp_cur = True, 1
        with mock.patch.object(main, "_save_json") as sv:
            p._tdp_save()
        self.assertNotIn("tdp", p.games.get("7", {}))
        sv.assert_not_called()


# ------------------------------------------------------------------ 5–6. вати APU і підпис spl

class ApuWatts(unittest.TestCase):
    def setUp(self):
        s = mock.patch.object(main.P.PowerCtl, "spl", {})
        s.start()
        self.addCleanup(s.stop)

    def rec(self, p, bat=(30.0, 50.0, True)):
        with mock.patch.object(main.P, "battery_power", return_value=bat), \
                mock.patch.object(main.P, "current_spl", return_value=None), \
                mock.patch.object(main.EN, "soc_power", return_value=None):
            p._tdp_watts_record()

    def test_on_charger_apu_watts_recorded(self):
        p = plugin()
        p.ac, p.tdp_cur, p.tdp_key = True, 1, "legion_go_s:ac:40"
        p.telemetry, p.thermal_t = {"watts": 14.2}, time.time()
        self.rec(p)
        g = p.games["7"]
        self.assertEqual(g["tdp_apu"]["legion_go_s:bat:40"]["p:balanced:n"], 14.2)
        self.assertNotIn("tdp_w", g)                            # вати системи з батареї на зарядці — ні

    def test_battery_keeps_system_watts_for_advisor(self):
        p = plugin()
        p.tdp_cur, p.tdp_key = 3, "legion_go_s:bat:40"
        p.telemetry, p.thermal_t = {"watts": 21.0}, time.time()
        self.rec(p)
        g = p.games["7"]
        self.assertEqual(g["tdp_apu"]["legion_go_s:bat:40"]["p:performance:n"], 21.0)
        self.assertEqual(g["tdp_w"]["legion_go_s:bat:40"]["p:performance:n"], 30.0)

    def test_soc_power_fallback(self):
        p = plugin()
        p.tdp_cur, p.tdp_key = 1, "k"
        p.telemetry, p.thermal_t = {"watts": 99.0}, 0.0       # застаріле — не беремо
        with mock.patch.object(main.EN, "soc_power", return_value=9.5):
            self.assertEqual(p._apu_watts(), 9.5)

    def test_not_cheaper_by_apu(self):
        p = plugin()
        p.tdp_cur, p.tdp_key = 3, "legion_go_s:ac:40"
        p.games["7"] = {"tdp_apu": {"legion_go_s:bat:40": {"p:performance:n": 15.0, "p:balanced:b": 14.8}},
                        "tdp_w": {"legion_go_s:ac:40": {"p:performance:n": 40.0, "p:balanced:b": 20.0}}}
        self.assertTrue(p._not_cheaper(2))                      # APU: 14,8 проти 15 — не економія
        p.games["7"]["tdp_apu"]["legion_go_s:bat:40"]["p:balanced:b"] = 12.0
        self.assertFalse(p._not_cheaper(2))

    def test_spl_label_from_measured_median_under_load(self):
        p = plugin()
        p.tdp_cur, p.tdp_key, p.thermal_t = 1, "k", time.time()
        saved = []
        p._run_io = lambda fn: fn()
        with mock.patch.object(main, "_save_json", lambda path, data: saved.append(dict(data))):
            p.tdp_gpu = 70.0                                    # GPU не повністю — не підпис
            for _ in range(20):
                p.telemetry = {"watts": 10.0}
                self.rec(p)
            self.assertNotIn("balanced", main.P.PowerCtl.spl)
            p.tdp_gpu = 96.0
            for w in [14.6, 15.2, 15.0, 14.9, 15.4, 15.1, 14.8, 15.0, 15.3, 14.7, 15.0, 15.1]:
                p.telemetry = {"watts": w}
                self.rec(p)
        self.assertEqual(main.P.PowerCtl.spl["balanced"], 15)
        self.assertEqual(saved[-1]["_v"], main.SPL_VER)

    def test_old_spl_json_ignored(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        f = os.path.join(tmp, "spl.json")
        C.save_json(f, {"performance": 23, "low-power": 21})
        self.assertEqual(main._load_spl(f), {})
        C.save_json(f, {"_v": main.SPL_VER, "balanced": 15})
        self.assertEqual(main._load_spl(f), {"balanced": 15})


class CurrentSpl(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.prof = os.path.join(self.tmp, "platform_profile")
        attrs = os.path.join(self.tmp, "fw", "lenovo-wmi-other-0", "attributes")
        self.attrs = attrs
        for p in (mock.patch.object(P, "PLATFORM_PROFILE", self.prof),
                  mock.patch.object(P, "FW_ATTRS", os.path.join(self.tmp, "fw", "*", "attributes"))):
            p.start()
            self.addCleanup(p.stop)

    def write(self, profile, spl, sppt, fppt):
        with open(self.prof, "w") as f:
            f.write(profile + "\n")
        for name, v in (("ppt_pl1_spl", spl), ("ppt_pl2_sppt", sppt), ("ppt_pl3_fppt", fppt)):
            os.makedirs(os.path.join(self.attrs, name), exist_ok=True)
            with open(os.path.join(self.attrs, name, "current_value"), "w") as f:
                f.write(f"{v}\n")

    def test_device_state_low_power_ignored(self):
        self.write("low-power", 21, 17, 36)                     # як на пристрої 19.12
        self.assertIsNone(P.current_spl())

    def test_custom_bad_order_ignored(self):
        self.write("custom", 21, 17, 36)
        self.assertIsNone(P.current_spl())

    def test_custom_ok(self):
        self.write("custom", 15, 20, 30)
        self.assertEqual(P.current_spl(), 15)


# ------------------------------------------------------------------ 7. фактична роздільність

class OptiRes(unittest.TestCase):
    def test_parse_fixture(self):
        with open(FIX, encoding="utf-8") as f:
            r = H.parse_opti_res(f.read())
        self.assertEqual(r, {"render": "960x600", "display": "1920x1200"})
        self.assertIsNone(H.parse_opti_res("[I] nothing here"))
        two = ("Render Resolution: 960x600, Display Resolution 1920x1200\n"
               "Render Resolution: 1152x720, Display Resolution 1440x900\n")
        self.assertEqual(H.parse_opti_res(two)["display"], "1440x900")    # остання пара

    def test_opti_res_only_this_session(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        dst = os.path.join(tmp, "OptiScaler.log")
        shutil.copy(FIX, dst)
        now = time.time()
        os.utime(dst, (now, now))
        with mock.patch.object(H, "load_game", return_value={}):
            self.assertEqual(H.opti_res("1895880", now - 60, (tmp,))["display"], "1920x1200")
            self.assertIsNone(H.opti_res("1895880", now + 60, (tmp,)))     # журнал минулої сесії
            self.assertIsNone(H.opti_res("1895880", 0, ()))                # OptiScaler немає

    def quiet_plugin(self):
        p = plugin("max_quiet")
        p.games["1895880"] = {"quiet_res": "1440x900"}
        p.appid, p.quiet_steam, p.quiet_res_on = "1895880", {"1895880"}, True
        return p

    def test_native_output_not_verified(self):
        p = self.quiet_plugin()
        with mock.patch.object(main, "_save_json"):
            p._qres_done("1895880", p.game_started, {"render": "960x600", "display": "1920x1200"})
        self.assertIs(p.quiet_res_verified, False)
        self.assertFalse(p.quiet_res_on)                        # підбір графіки — за фактичною роздільністю
        self.assertIs(p.games["1895880"]["quiet_res_check"]["ok"], False)
        self.assertIn("1920×1200", p._qres_note())
        self.assertIn("перезапусти", p._qres_note())
        self.assertEqual(p._render_size(), "рендер 600p з 1200p")

    def test_900p_verified(self):
        p = self.quiet_plugin()
        with mock.patch.object(main, "_save_json"):
            p._qres_done("1895880", p.game_started, {"render": "1152x720", "display": "1440x900"})
        self.assertIs(p.quiet_res_verified, True)
        self.assertTrue(p.quiet_res_on)
        self.assertIsNone(p._qres_note())

    def test_no_optiscaler_claims_nothing(self):
        p = self.quiet_plugin()
        p._qres_done("1895880", p.game_started, None)
        self.assertIsNone(p.quiet_res_verified)
        self.assertTrue(p.quiet_res_on)
        self.assertIsNone(p._qres_note())

    def test_tick_reads_log_from_game_dir(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        shutil.copy(FIX, os.path.join(tmp, "OptiScaler.log"))
        p = self.quiet_plugin()
        p.game_started = time.time() - 30
        tf = os.path.join(tmp, "tune.json")
        C.save_json(tf, {"1895880:legion_go_s": {"install": tmp}})
        with mock.patch.object(main, "TUNE_FILE", tf), mock.patch.object(H, "load_game", return_value={}), \
                mock.patch.object(main, "_save_json"):
            p._qres_tick(p.game_started + 10)                   # ще рано (< 20 с)
            self.assertIsNone(p.qres)
            p._qres_tick(time.time())
        self.assertEqual(p.qres["display"], "1920x1200")
        self.assertIs(p.quiet_res_verified, False)


# ------------------------------------------------------------------ 8. умови замірів

class Conditions(unittest.TestCase):
    def test_tune_cond(self):
        p = plugin("max_quiet")
        p.sfg, p.quiet_res_on, p.tdp_cur, p.ac = 2, True, 1, True
        c = p._tune_cond({"mem_drop": 1})
        self.assertEqual(c, {"mult": 2, "res": "900p", "quiet": "max_quiet", "tdp": "p:balanced:n", "mem": 1,
                             "ac": True})
        p.tm_capped = True
        self.assertTrue(p._tune_meta()["capped"])

    def test_history_records_conditions(self):
        c = {"mult": 2, "res": "900p", "quiet": "max_quiet", "tdp": "p:balanced:n", "mem": 0, "ac": False}
        e = {"level": 3, "history": [], "last": {"level": 3, "p10": 41.0, "gpu": 97, "capped": True, "c": c}}
        AT.decide(e, 40, 12)
        self.assertEqual(e["history"][-1]["c"], c)
        self.assertIs(e["history"][-1]["capped"], True)
        self.assertEqual(e["cond"], c)

    def test_filter_by_conditions(self):
        mako = {"mult": 2, "res": "native", "quiet": "off"}
        plain = {"mult": 1, "res": "native", "quiet": "off"}
        self.assertTrue(AT.cond_ok({"level": 1, "p10": 30}, plain))           # старий запис — сумісний
        self.assertFalse(AT.cond_ok({"level": 1, "p10": 30, "c": mako}, plain))
        self.assertTrue(AT.cond_ok({"level": 1, "p10": 30, "c": dict(plain, tdp="x", ac=True)}, plain))
        # на поточній сходинці — лише замір за інших умов: вимірюємо, а не вирішуємо за ним
        e = {"level": 3, "cond": plain, "history": [{"level": 3, "p10": 80, "c": mako}]}
        _l, note = AT.decide(e, 40, 12)
        self.assertIn("вимірюю", note)
        e = {"level": 3, "cond": plain, "history": [{"level": 3, "p10": 80}]}
        _l, note = AT.decide(e, 40, 12)
        self.assertNotIn("вимірюю", note)

    def test_quiet_level_key_and_fallback(self):
        p = plugin("max_quiet")
        self.assertEqual(p._level_key(), "7@max_quiet")
        self.assertEqual(p._level_key(quiet=False), "7")
        p.games["7"] = {"base": 60, "mult": 1, "device": "legion_go_s"}   # збережене до 0.95 (спільний ключ)
        self.assertEqual(p._saved_level()["base"], 60)
        p.games["7@max_quiet"] = {"drop_pending": {"base": 30}}          # без рівня — далі спільний
        self.assertEqual(p._saved_level()["base"], 60)
        p.games["7@max_quiet"] = {"base": 40, "mult": 2, "device": "legion_go_s"}
        self.assertEqual(p._saved_level()["base"], 40)
        p.settings["quiet"] = "off"
        self.assertEqual(p._level_key(), "7")
        self.assertEqual(p._saved_level()["base"], 60)
        p.device = dict(p.device, tv=True, max_hz=60)
        self.assertEqual(p._level_key(), "7@tv60")


if __name__ == "__main__":
    unittest.main()
