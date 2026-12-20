"""0.70: ціль ≥ VRR без генерації, економія у VRR, перегрів без керування живленням, HLX після
перенесення гри, вати зарядного блока."""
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


class Review070(unittest.TestCase):
    LEVELS = [{"profile": "low-power", "boost": False}, {"profile": "balanced", "boost": False},
              {"profile": "balanced", "boost": True}, {"profile": "performance", "boost": False},
              {"profile": "performance", "boost": True}]

    def test_current_index_with_boost(self):
        p = main.Plugin.__new__(main.Plugin)
        p.pw = types.SimpleNamespace(levels=self.LEVELS, snapshot=lambda: {"profile": "performance", "boost": "disabled"})
        self.assertEqual(p._tdp_current_index(), 3)                 # performance без турбо
        p.pw.snapshot = lambda: {"profile": "performance", "boost": "enabled"}
        self.assertEqual(p._tdp_current_index(), 4)

    def test_unplug_after_overheat_keeps_managing(self):
        p = main.Plugin.__new__(main.Plugin)
        p.thermal_owned, p.hot, p.power_user = True, True, False
        p.tdp_state, p.tdp_orig, p.tuning = "settled", {"profile": "performance"}, False
        p._tdp_wanted = lambda: "auto"
        p.pw = types.SimpleNamespace(available=True, levels=self.LEVELS, current_profile=lambda: "balanced")
        p._tdp_set = lambda *a: None
        p._tdp_saved_key = lambda: "k"
        p.games, p.appid = {}, "1"
        main.Plugin._tdp_begin(p)
        self.assertFalse(p.thermal_owned)                          # далі веде підбір живлення

    def test_memory_counts_only_game_swap(self):
        p = main.Plugin.__new__(main.Plugin)
        p.appid, p.settings = "1", {"autotune": True}
        p.game_started = __import__("time").time() - 1200
        p.reader = types.SimpleNamespace(swap_min=3.5, swap_peak=3.7, swap_vals=[3.6] * 50)
        p.psi0, p._psi_full_s = 0.0, (lambda: 0.0)
        p.entry = {"engine": "unreal"}
        p._modify_tune = lambda a, fn: fn(p.entry)
        p._notify = lambda *a: None
        p._memory_check()
        self.assertNotIn("mem_drop", p.entry)                      # підкачку набрав не цей запуск

    def test_tv_without_vrr_target(self):
        os.environ.pop("AUTOFPS_EXT_FG", None)
        st = {"mode": "vrr", "bat_mode": "vrr", "last_fg_mult": 1, "display_vrr": False}
        self.assertEqual(C.quality_target(st, DEV), 40)            # ТВ без VRR — LFC ні до чого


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
            saved = hlx.save_game
            hlx.save_game = lambda a, x: None
            try:
                out = hlx._relocate("5", g)
            finally:
                hlx.save_game = saved
            self.assertEqual(out["install"], os.path.join(sd, "common", "Game"))
            self.assertEqual(out["dir"], os.path.normpath(os.path.join(sd, "common", "Game", "Bin")))
        finally:
            hlx.C.HOME = orig
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
