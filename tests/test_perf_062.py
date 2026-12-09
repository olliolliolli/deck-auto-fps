"""Виправлення продуктивності 0.62: живлення не знижується на зарядці, ручний профіль поважається,
задушений CPU повертає авто-частоту GPU, ліміт не переписується без змін."""
import logging
import os
import sys
import types
import unittest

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
        orig = (main.write_mango_limit, main.apply_display)
        main.write_mango_limit = lambda v: calls.append(("m", v))
        main.apply_display = lambda *a, **k: calls.append(("d", a))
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
            main.write_mango_limit, main.apply_display = orig


if __name__ == "__main__":
    unittest.main()
