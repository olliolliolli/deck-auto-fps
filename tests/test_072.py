"""0.72: «Стабільний FPS і економія», турбо CPU A/B, рендер апскейлера, бібліотеки без дублів."""
import logging
import os
import shutil
import sys
import tempfile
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
import hlx  # noqa: E402
import fsr_common as O  # noqa: E402


def plugin(stable, ac):
    p = main.Plugin.__new__(main.Plugin)
    p.settings = {"mode": "vrr", "bat_mode": "vrr", "ac_mode": "vrr", "power_profiles": True,
                  "auto_tdp": "battery", "stable_mode": stable}
    p.device = {"id": "legion_go_s", "vrr": True, "max_hz": 120, "tiers": [30, 40, 60, 120]}
    p.ac = ac
    p.pw = types.SimpleNamespace(available=True)
    return p


class Stable(unittest.TestCase):
    def test_vrr_becomes_auto_and_power_managed(self):
        p = plugin(True, True)
        self.assertEqual(p._mode(), "auto")
        self.assertFalse(p._vrr())
        self.assertEqual(p._tdp_wanted(), "auto")              # і на зарядці
        q = plugin(False, True)
        self.assertEqual(q._mode(), "vrr")
        self.assertEqual(q._tdp_wanted(), "off")

    def test_fixed_limit_kept(self):
        p = plugin(True, False)
        p.settings["bat_mode"] = "45"
        self.assertEqual(p._mode(), "45")


class StableReview(unittest.TestCase):
    def test_mako_x2_vrr_base_45(self):
        p = plugin(True, False)
        p.device["tiers"] = [30, 40, 47, 60, 90, 120]
        p.settings["headroom"] = 0.95
        p.sfg, p.cur_info = 2, {}
        self.assertEqual(p._choose(48.0), (47, 2))              # 47×2 = 94 у межах VRR, не 30→60

    def test_waiting_released_when_enabled(self):
        p = plugin(True, False)
        p.phase, p.phase_t = "waiting", 0.0
        p.limit_user = None
        p._write_flags = lambda: None
        p._tdp_begin = lambda: None
        main.Plugin._after_setting(p, "stable_mode", True)
        self.assertEqual(p.phase, "warmup")


class Boost(unittest.TestCase):
    def test_decide(self):
        D = main.Plugin._boost_decide
        c = "bat:60:1"
        self.assertEqual(D({"on": [{"avg": 50, "p5": 40, "cond": c}] * 2,
                            "off": [{"avg": 50, "p5": 41, "cond": c}] * 2}), "off")
        self.assertEqual(D({"on": [{"avg": 55, "p5": 45, "cond": c}] * 2,
                            "off": [{"avg": 48, "p5": 38, "cond": c}] * 2}), "on")
        self.assertIsNone(D({"on": [{"avg": 50, "p5": 40, "cond": c}],
                             "off": [{"avg": 50, "p5": 40, "cond": c}] * 2}))


class Ratio(unittest.TestCase):
    def test_set_ratio_scaler_only(self):
        tmp = tempfile.mkdtemp()
        orig = (hlx.C.CFG_DIR,)
        hlx.C.CFG_DIR = os.path.join(tmp, "cfg")
        try:
            g = os.path.join(tmp, "game")
            os.makedirs(g)
            ini = os.path.join(g, "OptiScaler.ini")
            with open(ini, "w") as f:
                f.write("[UpscaleRatio]\nUpscaleRatioOverrideEnabled=auto\nUpscaleRatioOverrideValue=auto\n")
            hlx.save_game("1", {"enabled": True, "route": "scaler", "install": g, "dir": g,
                                "files": [{"rel": "OptiScaler.ini", "orig": None, "new": "x", "own": True}]})
            st = hlx.set_ratio("1", 2.0)
            self.assertEqual(st["ratio"], 2.0)
            with open(ini) as f:
                text = f.read()
            self.assertIn("UpscaleRatioOverrideEnabled=true", text)
            self.assertIn("UpscaleRatioOverrideValue=2.00", text)
            self.assertEqual(st["files"][0]["new"], O.sha256(ini))    # запис оновлено — не «зламано»
            hlx.save_game("2", {"enabled": True, "route": "direct", "install": g, "dir": g, "files": []})
            with self.assertRaises(RuntimeError):
                hlx.set_ratio("2", 2.0)
        finally:
            hlx.C.CFG_DIR = orig[0]
            shutil.rmtree(tmp, ignore_errors=True)


class Libs(unittest.TestCase):
    def test_find_install_dedup(self):
        tmp = tempfile.mkdtemp()
        orig = hlx.C.HOME
        hlx.C.HOME = tmp
        try:
            steam = os.path.join(tmp, ".local", "share", "Steam")
            os.makedirs(os.path.join(steam, "steamapps", "common", "G"))
            with open(os.path.join(steam, "steamapps", "libraryfolders.vdf"), "w") as f:
                f.write('"libraryfolders" { "0" { "path" "%s" } }' % steam)   # домашня — і в vdf
            with open(os.path.join(steam, "steamapps", "appmanifest_7.acf"), "w") as f:
                f.write('"AppState" { "installdir" "G" }')
            self.assertTrue(hlx.find_install("7").endswith(os.path.join("common", "G")))
        finally:
            hlx.C.HOME = orig
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
