"""0.70: ціль ≥ VRR без генерації, економія у VRR, перегрів без керування живленням, HLX після
перенесення гри, вати зарядного блока."""
import logging
import os
import shutil
import sys
import tempfile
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
import autofps_common as C  # noqa: E402
import hlx  # noqa: E402

DEV = {"id": "legion_go_s", "vrr": True, "vrr_range": [48, 120], "quality_target": 40, "max_hz": 120,
       "tiers": [30, 40, 60, 120]}


class Target(unittest.TestCase):
    def test_vrr_without_fg_at_least_48(self):
        old = os.environ.pop("AUTOFPS_EXT_FG", None)
        try:
            self.assertEqual(C.quality_target({"mode": "vrr", "bat_mode": "vrr", "last_fg_mult": 1}, DEV), 48)
            self.assertEqual(C.quality_target({"mode": "vrr", "bat_mode": "vrr", "last_fg_mult": 2}, DEV), 40)
            self.assertEqual(C.quality_target({"mode": "60", "bat_mode": "60"}, DEV), 60)
        finally:
            if old is not None:
                os.environ["AUTOFPS_EXT_FG"] = old


class Power(unittest.TestCase):
    def plugin(self, eco, ac):
        p = main.Plugin.__new__(main.Plugin)
        p.pw = types.SimpleNamespace(available=True)
        p.settings = {"auto_tdp": "battery", "vrr_eco": eco}
        p.ac = ac
        p._vrr = lambda: True
        return p

    def test_vrr_eco(self):
        self.assertEqual(self.plugin(False, False)._tdp_wanted(), "off")
        self.assertEqual(self.plugin(True, False)._tdp_wanted(), "auto")
        self.assertEqual(self.plugin(True, True)._tdp_wanted(), "off")      # на зарядці — ні

    def test_thermal_takes_over_when_unmanaged(self):
        p = main.Plugin.__new__(main.Plugin)
        p.appid, p.power_user = "1", False
        p.hot, p.hot_since, p.cool_since, p.thermal_t = True, 1.0, 0, 0
        p.tdp_state, p.tdp_cur = "off", None
        p.pw = types.SimpleNamespace(available=True, levels=[{"profile": "low-power"}, {"profile": "balanced"},
                                                             {"profile": "performance"}],
                                     snapshot=lambda: {"profile": "performance"})
        sets, restored = [], []
        p._tdp_set = lambda i, why="": sets.append(i)
        p._tdp_restore = lambda: restored.append(1)
        p._tdp_label = lambda: "Збалансований"
        p._notify = lambda *a: None
        temps = iter([92, 70])
        orig = main.P.telemetry
        main.P.telemetry = lambda: {"temp": next(temps)}
        try:
            p._thermal_tick(100.0)
            self.assertEqual(sets, [1])                     # крок униз з «Продуктивного»
            self.assertTrue(p.thermal_owned)
            p.hot, p.hot_since = False, 0                   # охололо (гістерезис пройдено)
            p._thermal_tick(200.0)
            self.assertEqual(restored, [1])
            self.assertEqual(p.tdp_state, "off")
        finally:
            main.P.telemetry = orig


class Relocate(unittest.TestCase):
    def test_moved_game_found(self):
        tmp = tempfile.mkdtemp()
        orig = hlx.C.HOME
        hlx.C.HOME = tmp
        try:
            steam = os.path.join(tmp, ".local", "share", "Steam", "steamapps")
            sd = os.path.join(tmp, "sd", "steamapps")
            os.makedirs(os.path.join(sd, "common", "Game", "Bin"))
            os.makedirs(steam)
            with open(os.path.join(steam, "libraryfolders.vdf"), "w") as f:
                f.write('"libraryfolders" { "1" { "path" "%s" } }' % os.path.join(tmp, "sd"))
            with open(os.path.join(sd, "appmanifest_5.acf"), "w") as f:
                f.write('"AppState" { "installdir" "Game" }')
            g = {"install": "/gone/Game", "dir": "/gone/Game/Bin"}
            hlx.save_game = lambda a, x: None
            out = hlx._relocate("5", g)
            self.assertEqual(out["install"], os.path.join(sd, "common", "Game"))
            self.assertEqual(out["dir"], os.path.normpath(os.path.join(sd, "common", "Game", "Bin")))
        finally:
            hlx.C.HOME = orig
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
