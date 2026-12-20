"""0.99.7: спливаючі сповіщення — лише про падіння / зависання гри; решта тільки в журналі плагіна."""
import logging
import os
import sys
import types
import unittest

import _home  # noqa: E402  тимчасова домашня тека — до імпорту модулів плагіна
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


class FakeLoop:
    def __init__(self):
        self.calls = 0

    def call_soon_threadsafe(self, fn):
        self.calls += 1


class Toasts(unittest.TestCase):
    def setUp(self):
        self.p = main.Plugin.__new__(main.Plugin)
        self.p.events = []
        self.p.appid = "1"
        self.p.loop = FakeLoop()

    def test_regular_event_only_logged(self):
        self.p._notify("AutoFPS: відеопам'ять", "щось сталося")
        self.assertEqual(self.p.loop.calls, 0)
        self.assertEqual(self.p.events[-1]["title"], "AutoFPS: відеопам'ять")
        self.assertFalse(self.p.events[-1]["crash"])

    def test_crash_toasts(self):
        self.p._notify("AutoFPS: гра впала", "причина", toast=True)
        self.assertEqual(self.p.loop.calls, 1)
        self.assertTrue(self.p.events[-1]["crash"])

    def test_log_keeps_40(self):
        for i in range(60):
            self.p._notify("t", str(i))
        self.assertEqual(len(self.p.events), 40)
        self.assertEqual(self.p.events[-1]["body"], "59")

    def test_only_crash_calls_toast(self):
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        n = src.count("toast=True)")
        self.assertGreaterEqual(n, 10)
        for bad in ("графіку підібрано", "тихий режим\",", "відеопам'ять заповнюється"):
            i = src.find(bad)
            if i >= 0:
                self.assertNotIn("toast=True", src[i:i + 400].split("self._notify(")[0])


if __name__ == "__main__":
    unittest.main()
