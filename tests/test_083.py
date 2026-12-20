"""0.83: MangoHud посеред гри не перечитується, детектор падінь, економ з підлогою, вихід через Steam."""
import json
import logging
import os
import shutil
import sys
import tempfile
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
import autotune as AT  # noqa: E402
import autofps_common as C  # noqa: E402
import journal as J  # noqa: E402


class MangoWrite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.orig = (main.MANGO_LIMIT_FILE, main._mango_last[0], main._mango_lock[0])
        main.MANGO_LIMIT_FILE = os.path.join(self.tmp, "m.conf")
        with open(main.MANGO_LIMIT_FILE, "w") as f:
            f.write("fps_limit=045\n")
        main._mango_last[0] = main._mango_file_value()
        main._mango_lock[0] = 0.0

    def tearDown(self):
        main.MANGO_LIMIT_FILE, main._mango_last[0], main._mango_lock[0] = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_same_value_no_write_fixed_length(self):
        self.assertEqual(main._mango_last[0], 45)
        self.assertFalse(main.write_mango_limit(45))
        self.assertTrue(main.write_mango_limit(40))
        with open(main.MANGO_LIMIT_FILE) as f:
            self.assertEqual(f.read(), "fps_limit=040\n")

    def test_locked_mid_game(self):
        main._mango_lock[0] = time.time() - 1
        self.assertIsNone(main.write_mango_limit(30))
        self.assertTrue(main.write_mango_limit(30, force=True))


class StartCap(unittest.TestCase):
    def run_cap(self, settings, ext_fg, games=None, mult=2):
        orig = (C.settings_for, C.load_json, C.detect_device)
        C.settings_for = lambda a, base=None: settings
        C.load_json = lambda p, dflt=None: games or {}
        C.detect_device = lambda: {"max_hz": 120}
        import mako as M
        om = M.multiplier
        M.multiplier = lambda ac=False, appid=None: mult
        try:
            return C.start_cap("7", ext_fg)
        finally:
            C.settings_for, C.load_json, C.detect_device = orig
            M.multiplier = om

    def test_cases(self):
        self.assertEqual(self.run_cap({"bat_mode": "45", "ac_mode": "45"}, True), 45)
        self.assertEqual(self.run_cap({"bat_mode": "90", "ac_mode": "90"}, True), 60)     # 90 з ×2 — не вище 120/2
        self.assertEqual(self.run_cap({"bat_mode": "45", "ac_mode": "45"}, False), 0)     # без MAKO — gamescope
        self.assertEqual(self.run_cap({"bat_mode": "45", "ac_mode": "45"}, False, {"7": {"mango_cap": True}}, 1), 45)
        self.assertEqual(self.run_cap({"enabled": False, "bat_mode": "45"}, True), 0)
        self.assertEqual(self.run_cap({"bat_mode": "vrr", "ac_mode": "vrr"}, True), 60)


class Crash(unittest.TestCase):
    def test_detect_and_disable_ll(self):
        p = main.Plugin.__new__(main.Plugin)
        p.appid, p.game_started, p.events = "3489700", 0.0, []
        p.reader = types.SimpleNamespace(path="/x/SB-Win64-Shipping_2026-12-11_23-59-15.csv")
        calls = []
        orig = (main.subprocess.run, main.H.load_game, main.H.set_ll)
        main.subprocess.run = lambda *a, **k: types.SimpleNamespace(
            stdout="Process 79378 (SB-Win64-Shippi) of user 1000 terminated abnormally with signal 11/SEGV, processing...\n")
        main.H.load_game = lambda a: {"ll_limit": True}
        main.H.set_ll = lambda a, on: calls.append((a, on))
        try:
            p._crash_check()                                     # без io — виконується одразу
        finally:
            main.subprocess.run, main.H.load_game, main.H.set_ll = orig
        self.assertEqual(calls, [("3489700", False)])
        self.assertIn("впала", p.events[-1]["title"])


class EcoFloor(unittest.TestCase):
    def test_decide_respects_floor(self):
        e = {"level": 3, "history": [{"level": 1, "p10": 50.7}, {"level": 3, "p10": 60.0}], "eco_min": 3}
        lvl, _n = AT.decide(e, 48, 12, int(e["eco_min"]))
        self.assertGreaterEqual(lvl, 3)


class Journal(unittest.TestCase):
    def test_steam_exit_is_not_crash(self):
        tmp = tempfile.mkdtemp()
        man = os.path.join(tmp, "manifest.json")
        with open(man, "w") as f:
            json.dump({"entries": [{"kind": "file"}]}, f)
        orig = (J._session_dir, J._manifest, J.rollback)
        rolled = []
        J._session_dir = lambda a, s: tmp
        J._manifest = lambda s: man
        J.rollback = lambda s: rolled.append(1) or []
        try:
            J.end("1", 14, 130, 20, "s")
            self.assertEqual(rolled, [])                           # вихід через Steam — без відкату
        finally:
            J._session_dir, J._manifest, J.rollback = orig
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
