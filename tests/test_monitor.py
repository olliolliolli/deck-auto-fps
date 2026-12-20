"""Моніторинг: рішення за середнім FPS за хвилину, а не за найгіршою секундою."""
import logging
import os
import sys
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


class Monitor(unittest.TestCase):
    def setUp(self):
        p = main.Plugin.__new__(main.Plugin)
        p.base, p.mult, p.sfg = 50, 1, 1
        p.phase, p.phase_t = "locked", 0.0
        p.samples, p.bad_windows, p.idle_windows = [], 0, 0
        p.gpu_state, p.last_apply, p.last_probe = "off", 1e12, 0
        p.settings = {"drop_ratio": 0.88}
        p.device = {"tiers": [30, 40, 60, 120]}
        p.downs = []
        p._apply = lambda: None
        p._gpu_rescue = lambda *a: False
        p._tdp_rescue = lambda: False
        p._record_tune = lambda *a, **k: None
        p._step_down = lambda now, v: p.downs.append(round(v, 1))
        self.p = p
        self.t = 20.0

    def play(self, seconds, fps):
        """Подати семпли (4 за секунду) і викликати частину _tick для стану locked."""
        for _ in range(int(seconds)):
            for k in range(4):
                self.p.samples.append((self.t + k * 0.25, fps, 99))
            self.t += 1
            if int(self.t) % 10 == 0:
                main.Plugin._monitor_locked(self.p, self.t)

    def test_short_heavy_scene_ignored(self):
        for _ in range(5):              # 5 хв: 50 с легко, 10 с важко (35 FPS)
            self.play(50, 56)
            self.play(10, 35)
        self.assertEqual(self.p.downs, [])

    def test_sustained_drop_lowers(self):
        self.play(60, 55)
        self.play(70, 40)
        self.assertEqual(len(self.p.downs), 1)
        self.assertLess(self.p.downs[0], 44)



class TV(unittest.TestCase):
    def plugin(self, mode, ac=True):
        p = main.Plugin.__new__(main.Plugin)
        p.ac = ac
        p.sfg = 1
        p.settings = {"mode": "auto", "power_profiles": True, "ac_mode": mode, "bat_mode": mode}
        p.device = main.tv_profile({"id": "legion_go_s", "vrr": True, "tiers": [30, 40, 47, 60, 90, 120]},
                                   120, False)
        return p

    def test_profile_dividers(self):
        d = main.tv_profile({"vrr": True}, 120, False)
        self.assertEqual(d["tiers"], [30, 40, 60, 120])
        self.assertFalse(d["vrr"])
        self.assertEqual(main.tv_profile({}, 60, False)["tiers"], [30, 60])

    def test_vrr_without_tv_vrr_becomes_auto(self):
        self.assertEqual(self.plugin("vrr")._mode(), "auto")

    def test_fg_on_tv_even_output(self):
        p = self.plugin("50")
        p.sfg = 2
        self.assertEqual(p._mode(), "30")             # 40×2=80 нерівно на 120 Гц → 30×2=60
        p = self.plugin("60")
        p.sfg = 2
        self.assertEqual(p._mode(), "60")             # 60×2=120

    def test_must_cap_on_tv_with_fg(self):
        p = self.plugin("vrr")
        self.assertFalse(p._must_cap())
        p.sfg = 2
        self.assertTrue(p._must_cap())
        p.mango_cap, p.phase, p.base, p.mult = True, "locked", 30, 2
        self.assertEqual(p._mango_cap_value(), 30)

    def test_choose_fg_on_tv(self):
        p = self.plugin("vrr")
        p.sfg = 2
        p.settings.update(headroom=0.95, fg_mode="external")
        p.cur_info = {}
        self.assertEqual(main.Plugin._choose(p, 50), (30, 2))
        self.assertEqual(main.Plugin._choose(p, 65), (60, 2))
        self.assertEqual(main.Plugin._choose(p, 25), (30, 2))

    def test_uneven_limit_snaps_down(self):
        self.assertEqual(self.plugin("50")._mode(), "40")
        self.assertEqual(self.plugin("60")._mode(), "60")


if __name__ == "__main__":
    unittest.main()
