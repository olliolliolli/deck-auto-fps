"""0.74.1: перше встановлення — перевірений набір налаштувань; наявні налаштування не чіпаються."""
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


class FirstRun(unittest.TestCase):
    def test_vrr_device(self):
        s = main.first_run_settings({"vrr": True})
        self.assertEqual((s["mode"], s["bat_mode"], s["ac_mode"]), ("vrr", "40", "vrr"))
        self.assertTrue(s["stable_mode"] and s["vrr_eco"] and s["boost_ab"])
        self.assertTrue(s["vrr_migrated"] and s["ui_fps_migrated"])     # міграції не перепишуть 40 на VRR

    def test_no_vrr_device(self):
        s = main.first_run_settings({"vrr": False})
        self.assertEqual((s["mode"], s["bat_mode"], s["ac_mode"]), ("auto", "40", "auto"))

    def test_defaults_for_existing_users_unchanged(self):
        self.assertFalse(main.DEFAULT_SETTINGS["stable_mode"])
        self.assertFalse(main.DEFAULT_SETTINGS["boost_ab"])
        self.assertNotIn("speaker_boost", main.FIRST_RUN)


if __name__ == "__main__":
    unittest.main()
