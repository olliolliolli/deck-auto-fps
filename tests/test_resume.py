"""Поведінка після сну: пауза, очищення буферів, без хибних рішень, повернення налаштувань."""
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


class Obj:
    pass


def plugin():
    p = main.Plugin.__new__(main.Plugin)
    p.samples = [(1.0, 60, 90)] * 30
    p.tdp_samples, p.gpu_samples, p.gpu_hw, p.tm_raw = [1], [1], [1], [1]
    p.phase, p.phase_t, p.game_started = "waiting", 100.0, 50.0
    p.applied_key = ("x",)
    return p


class Resume(unittest.TestCase):
    def test_on_resume_resets(self):
        p = plugin()
        p._on_resume(600)
        self.assertEqual((p.samples, p.tdp_samples, p.gpu_samples, p.tm_raw), ([], [], [], []))
        self.assertEqual(p.phase_t, 700.0)                 # сон не рахується як «3 хв у меню»
        self.assertIsNone(p.applied_key)
        self.assertTrue(p.resume_reapply)
        self.assertGreater(p.resume_hold, time.monotonic())

    def test_game_started_not_shifted_and_probe_restarts(self):
        p = plugin()
        p._on_resume(600)
        self.assertEqual(p.game_started, 50.0)             # інакше OptiScaler «не завантажився»
        p = plugin()
        p.phase = "probe"
        p._on_resume(600)
        self.assertEqual(p.phase, "warmup")

    def test_no_decisions_right_after_resume(self):
        p = plugin()
        p._on_resume(600)
        now = time.time()
        p.samples = [(now - i * 0.25, 60, 95) for i in range(40)]
        self.assertFalse(p._perf_window(now)[0])
        self.assertTrue(p._just_resumed(now))
        self.assertFalse(p._just_resumed(now + 30))

    def test_reapply_restores_gpu_clock(self):
        p = plugin()
        p.appid, p.tdp_cur, p.tdp_state, p.gpu_cur = "1", 2, "settled", 1600
        calls = []
        p.pw = Obj()
        p.pw.available = True
        p.pw.apply = lambda i: calls.append(("tdp", i))
        p.pw.matches = lambda i: None                     # steamos-manager ще не відповідає
        p.gc = Obj()
        p.gc.available = True
        p.gc.level = lambda: "auto"                        # система скинула ручну частоту
        p.gc.clock = lambda: None
        p.gc.set_clock = lambda mhz: calls.append(("gpu", mhz))
        p._reapply_after_resume()
        self.assertEqual(calls, [("tdp", 2), ("gpu", 1600)])

    def test_hotplug_during_resume_rechecks(self):
        p = plugin()
        p.hp_ext = {"connector": "DP-2", "w": 3840, "h": 2160}
        p.resume_hold = time.monotonic() + 8
        orig = main.C.external_display
        main.C.external_display = lambda *a: None
        scheduled = []

        class L:
            def call_later(self, t, fn):
                scheduled.append(t)
        orig_loop = main.asyncio.get_event_loop
        main.asyncio.get_event_loop = lambda: L()
        try:
            p._hotplug_check()
        finally:
            main.C.external_display = orig
            main.asyncio.get_event_loop = orig_loop
        self.assertEqual(scheduled, [5.0])
        self.assertIsNotNone(p.hp_ext)                     # ТВ ще не вважаємо відключеним


if __name__ == "__main__":
    unittest.main()
