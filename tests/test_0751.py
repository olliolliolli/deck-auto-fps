"""0.75.1: Space Marine 2 — роздільність рендеру FSR 4 замість зашифрованого файлу графіки."""
import os
import shutil
import sys
import tempfile
import unittest

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import autotune as AT  # noqa: E402
import hlx  # noqa: E402
import advisor as ADV  # noqa: E402


class OptiRatio(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.orig = hlx.C.CFG_DIR
        hlx.C.CFG_DIR = os.path.join(self.tmp, "cfg")
        self.g = os.path.join(self.tmp, "game")
        os.makedirs(self.g)
        self.ini = os.path.join(self.g, "OptiScaler.ini")
        with open(self.ini, "w") as f:
            f.write("[UpscaleRatio]\nUpscaleRatioOverrideEnabled=auto\nUpscaleRatioOverrideValue=auto\n")
        hlx.save_game("2183900", {"enabled": True, "route": "scaler", "install": self.g, "dir": self.g,
                                  "files": [{"rel": "OptiScaler.ini", "orig": None, "new": "x", "own": True}]})
        self.a = AT.OptiRatioAdapter(self.g, os.path.join(self.tmp, "compat"), {"res": [1920, 1200]})
        self.a.appid = "2183900"

    def tearDown(self):
        hlx.C.CFG_DIR = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ladder_and_write(self):
        self.assertEqual(self.a.locate(), self.ini)
        lad = self.a.ladder(self.a.read(self.ini))
        self.assertEqual([v["ratio"] for v in lad], ["1.50", "1.70", "2.00"])
        self.a.write(self.ini, lad[2])
        self.assertEqual(self.a.read(self.ini), lad[2])                    # перевірка запису проходить
        with open(self.ini) as f:
            self.assertIn("UpscaleRatioOverrideValue=2.00", f.read())
        self.assertEqual(self.a.describe(lad[2]), "рендер FSR 4: 50 %")
        self.assertEqual(self.a.describe(lad[1]), "рендер FSR 4: 59 %")
        self.a.restore(self.ini, lad[0])                                    # «як у грі», не 1.5
        self.assertEqual(self.a.read(self.ini)["ratio"], "0.00")

    def test_small_screen_and_cpu(self):
        a = AT.OptiRatioAdapter(self.g, "", {"res": [1280, 800]})
        self.assertEqual([v["ratio"] for v in a.ladder({"ratio": "0.00"})], ["1.50"])
        a.bound = "cpu"
        self.assertEqual(len(a.ladder({"ratio": "0.00"})), 1)

    def test_ini_missing_after_safe_mode(self):
        os.remove(self.ini)
        self.assertEqual(self.a.locate(), self.ini)                        # підбір не губиться
        self.a.write(self.ini, {"ratio": "1.70"})
        self.assertEqual(hlx.load_game("2183900")["ratio"], 1.7)          # hlx застосує при встановленні

    def test_not_scaler(self):
        hlx.save_game("2183900", {"enabled": True, "route": "direct", "install": self.g, "dir": self.g})
        self.assertIsNone(self.a.locate())


class Encrypted(unittest.TestCase):
    def test_ssf1_reason(self):
        tmp = tempfile.mkdtemp()
        try:
            d = os.path.join(AT.user_root(tmp), "AppData", "Local", "Saber", "Space Marine 2", "storage", "platform", "config")
            os.makedirs(d)
            with open(os.path.join(d, "video.cfg"), "wb") as f:
                f.write(b"SSF1" + b"\0" * 60)
            self.assertEqual(AT._why_not_found("2183900", tmp)[0], "settings_encrypted")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class AdvisorSkip(unittest.TestCase):
    def test_no_render50_when_autotune_owns_ratio(self):
        rec = {"bat_s": 1800, "base": 40, "prof": {"p:performance:n": {"s": 1800, "sys": 30, "soc": 22, "fps": 40,
                                                                      "gpu": 97, "br": 30}},
               "hlx": {"route": "scaler", "ratio": 0}, "mem": {}}
        ctx = {"tune": {"engine": "opti_ratio", "bound": "gpu"}}
        self.assertFalse([i for i in ADV.advise(rec, ctx) if i["id"] == "render50"])
        ctx["tune"]["engine"] = "unknown"
        self.assertTrue([i for i in ADV.advise(rec, ctx) if i["id"] == "render50"])


if __name__ == "__main__":
    unittest.main()
