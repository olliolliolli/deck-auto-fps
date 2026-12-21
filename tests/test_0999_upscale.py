"""0.99.9: режим апскейлера (пресет DLSS / FSR) примусово через OptiScaler — загальний і свій для гри."""
import json
import os
import shutil
import sys
import tempfile
import unittest

import _home  # noqa: E402  тимчасова домашня тека — до імпорту модулів плагіна
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
_home.isolate()
import hlx  # noqa: E402


class Upscale(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.orig = (hlx.C.CFG_DIR, hlx.C.SETTINGS_FILE)
        hlx.C.CFG_DIR = os.path.join(self.tmp, "cfg")
        os.makedirs(hlx.C.CFG_DIR)
        hlx.C.SETTINGS_FILE = os.path.join(hlx.C.CFG_DIR, "settings.json")
        self.g = os.path.join(self.tmp, "game")
        os.makedirs(self.g)
        self.ini = os.path.join(self.g, "OptiScaler.ini")
        with open(self.ini, "w") as f:
            f.write("[UpscaleRatio]\nUpscaleRatioOverrideEnabled=auto\nUpscaleRatioOverrideValue=auto\n")
        hlx.save_game("1", {"enabled": True, "route": "scaler", "install": self.g, "dir": self.g,
                            "files": [{"rel": "OptiScaler.ini", "orig": None, "new": "x", "own": True}]})

    def tearDown(self):
        hlx.C.CFG_DIR, hlx.C.SETTINGS_FILE = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def glob(self, mode):
        with open(hlx.C.SETTINGS_FILE, "w") as f:
            json.dump({"upscale_mode": mode}, f)

    def text(self):
        with open(self.ini) as f:
            return f.read()

    def test_per_game_mode_written(self):
        g = hlx.set_mode("1", "performance")
        self.assertEqual(g["ratio"], 2.0)
        self.assertIn("UpscaleRatioOverrideValue=2.00", self.text())
        self.assertEqual(hlx.upscale_mode("1"), ("performance", "game"))

    def test_global_mode_applied_at_launch_and_reset(self):
        self.glob("ultra")
        g = hlx.load_game("1")
        self.assertTrue(hlx._sync_mode("1", g))
        self.assertEqual(g["ratio"], 3.0)
        self.assertIn("UpscaleRatioOverrideValue=3.00", self.text())
        self.assertFalse(hlx._sync_mode("1", g))            # без змін — нічого не пише
        self.glob("game")                                    # загальний назад «як вибрала гра»
        self.assertTrue(hlx._sync_mode("1", g))
        self.assertEqual(g["ratio"], 0)
        self.assertIn("UpscaleRatioOverrideEnabled=auto", self.text())

    def test_game_override_beats_global(self):
        self.glob("performance")
        g = hlx.set_mode("1", "quality")
        self.assertEqual(g["ratio"], 1.5)
        g = hlx.set_mode("1", "game")                        # явно «як у грі» — навіть коли загальний інший
        self.assertEqual(g["ratio"], 0)
        g = hlx.set_mode("1", None)                          # як для всіх → загальний «Продуктивність»
        self.assertEqual(g["ratio"], 2.0)

    def test_inherited_game_keeps_autotune_ratio(self):
        g = hlx.load_game("1")
        g["ratio"] = 1.7                                     # підбір AutoFPS (opti_ratio) — не наш режим
        hlx.save_game("1", g)
        self.assertFalse(hlx._sync_mode("1", hlx.load_game("1")))
        self.assertEqual(hlx.load_game("1")["ratio"], 1.7)

    def test_running_game_only_remembers(self):
        g = hlx.set_mode("1", "quality", apply=False)        # гра запущена — ini не чіпаємо
        self.assertEqual(g["ratio_mode"], "quality")
        self.assertIn("UpscaleRatioOverrideEnabled=auto", self.text())
        g = hlx.load_game("1")
        self.assertTrue(hlx._sync_mode("1", g))              # наступний запуск (ensure) — застосовано
        self.assertIn("UpscaleRatioOverrideValue=1.50", self.text())

    def test_direct_route_untouched(self):
        hlx.save_game("2", {"enabled": True, "route": "direct", "install": self.g, "dir": self.g, "files": []})
        self.assertFalse(hlx._sync_mode("2", hlx.load_game("2")))
        with self.assertRaises(ValueError):
            hlx.set_mode("1", "nonsense")


if __name__ == "__main__":
    unittest.main()
