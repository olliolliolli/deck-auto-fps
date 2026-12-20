"""Виправлення продуктивності 0.62: живлення не знижується на зарядці, ручний профіль поважається,
задушений CPU повертає авто-частоту GPU, ліміт не переписується без змін."""
import logging
import os
import sys
import time
import types
import unittest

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


class Defaults(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(main.DEFAULT_SETTINGS["auto_tdp"], "battery")
        self.assertFalse(main.DEFAULT_SETTINGS["auto_gpu_clock"])


class Fake:
    """Мінімальний стан Plugin для окремих методів."""


def plugin():
    p = main.Plugin.__new__(main.Plugin)
    p.settings = {"quality_target": "auto", "bat_mode": "vrr", "mode": "vrr"}
    p.device = {"id": "legion_go_s", "vrr": True, "max_hz": 120, "tiers": [30, 40, 60, 120],
                "quality_target": 40}
    p.ac = False
    return p


class Power(unittest.TestCase):
    def test_vrr_threshold_no_fps_loss(self):
        p = plugin()
        p._vrr = lambda: True
        p.tdp_ref = 60.0
        self.assertGreaterEqual(p._tdp_threshold(), 58.0)

    def test_manual_profile_respected(self):
        p = plugin()
        p.tdp_state, p.tdp_cur, p.phase = "settled", 1, "locked"
        p.tdp_check_t, p.gpu_cur, p.tdp_orig = 0, None, {"profile": "x"}
        applied = []
        pw = Fake()
        pw.levels = [{"profile": "low-power"}, {"profile": "balanced"}]
        pw.current_profile = lambda: "performance"
        pw.apply = lambda i: applied.append(i)
        p.pw = pw
        p._thermal_tick = lambda now: None
        p._forget_orig = lambda k: None
        p._tdp_tick(1000.0)
        self.assertEqual(p.tdp_state, "off")
        self.assertEqual(applied, [])

    def test_incomplete_snapshot_not_managed(self):
        p = plugin()
        p.tdp_orig, p.tdp_cur, p.tdp_state = None, None, "descending"
        pw = Fake()
        pw.kind = "profiles"
        pw.levels = [{"profile": "a"}]
        pw.snapshot = lambda: {"profile": None}
        pw.apply = lambda i: self.fail("не мав застосовувати")
        p.pw = pw
        p._tdp_set(0, "(тест)")
        self.assertEqual(p.tdp_state, "off")


class Apply(unittest.TestCase):
    def test_no_rewrite_without_change(self):
        p = plugin()
        calls = []
        orig = (main.write_mango_limit, main.apply_display, main.get_root_atoms)
        main.write_mango_limit = lambda v: calls.append(("m", v))
        main.apply_display = lambda *a, **k: calls.append(("d", a))
        main.get_root_atoms = lambda *n: {"GAMESCOPE_FPS_LIMIT": 120}   # без справжнього xprop (на пристрої він є)
        try:
            p.phase, p.sfg, p.mult, p.base = "locked", 0, 1, 60
            p._vrr = lambda: True
            p._out_fps = lambda: 60
            p._mango_cap_value = lambda: 0
            p._apply()
            n = len(calls)
            p._apply()
            self.assertEqual(len(calls), n)          # повторно — нічого не пишемо
            p.base = 40
            p._out_fps = lambda: 40
            p._apply()
            self.assertGreater(len(calls), n)        # змінилося — пишемо
        finally:
            main.write_mango_limit, main.apply_display, main.get_root_atoms = orig



class Review062(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.orig = (main.write_mango_limit, main.apply_display, main.get_root_atoms)
        main.write_mango_limit = lambda v: self.calls.append(("m", v))
        main.apply_display = lambda *a, **k: self.calls.append(("d", a))
        self.atom = {"GAMESCOPE_FPS_LIMIT": 60}
        main.get_root_atoms = lambda *n: dict(self.atom)
        p = plugin()
        p.phase, p.sfg, p.mult, p.base = "locked", 0, 1, 60
        p._vrr = lambda: False
        p._out_fps = lambda: 60
        p._mango_cap_value = lambda: 0
        p.device = dict(p.device, refresh_control=False)
        self.p = p

    def tearDown(self):
        main.write_mango_limit, main.apply_display, main.get_root_atoms = self.orig

    def n_after(self):
        n = len(self.calls)
        self.p._apply()
        return len(self.calls) - n

    def test_rewrite_after_restore_tv_and_external_change(self):
        self.p._apply()
        self.assertEqual(self.n_after(), 0)
        self.p._restore_display()
        self.assertGreater(self.n_after(), 0)                       # після «вимкнути/увімкнути»
        self.p.device = main.tv_profile(self.p.device, 120, False)
        self.assertGreater(self.n_after(), 0)                       # підключили ТВ
        self.p.game_started = time.time()
        self.atom = {"GAMESCOPE_FPS_LIMIT": 30}
        self.assertGreater(self.n_after(), 0)                       # Steam змінив ліміт при старті — відновлюємо

    def test_user_limit_respected(self):
        self.p.game_started = time.time() - 120
        self.p.resume_t = 0
        self.p._apply()
        self.atom = {"GAMESCOPE_FPS_LIMIT": 40}                     # хтось змінив ліміт
        self.assertEqual(self.n_after(), 0)                         # перша перевірка — чекаємо
        self.assertIsNone(getattr(self.p, "limit_user", None))
        self.assertEqual(self.n_after(), 0)                         # те саме вдруге (кнопки не відомі) — гравець
        self.assertEqual(self.p.limit_user, 40)

    def test_steam_rewrite_restored_when_keys_work(self):
        self.p.game_started = time.time() - 120
        self.p.resume_t = 0
        self.p.keys_ok = True                                       # події кнопок працюють
        self.p._apply()
        self.atom = {"GAMESCOPE_FPS_LIMIT": 40}                     # змінив Steam (меню не відкривали)
        self.assertGreater(self.n_after(), 0)                       # — повертаємо свій
        self.p.qam_t = time.time()                                  # гравець відкрив меню
        self.atom = {"GAMESCOPE_FPS_LIMIT": 45}
        self.assertEqual(self.n_after(), 0)
        self.assertEqual(self.p.limit_user, 45)

    def test_power_user_sticky(self):
        p = self.p
        p.power_user = True
        p.tdp_state = "settled"
        p._tdp_wanted = lambda: self.fail("не мав вирішувати живлення")
        main.Plugin._tdp_begin(p)
        self.assertEqual(p.tdp_state, "off")
        p.gc = Fake()
        p.gc.available = True
        p.tuning, p.calib = False, None
        p.settings["auto_gpu_clock"] = True
        self.assertFalse(p._gpu_wanted())

    def test_mangohud_log_not_disabled(self):
        with open(os.path.join(ROOT, "defaults", "bin", "autofps"), encoding="utf-8") as f:
            self.assertNotIn("no_display", f.read())

if __name__ == "__main__":
    unittest.main()
