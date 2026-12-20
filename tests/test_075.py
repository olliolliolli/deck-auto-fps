"""0.75: FSR 4 Lite в іграх з античитом — справжній exe за EAC, автоприбирання, якщо гру не пустили."""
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
import fsr_common as O  # noqa: E402


class EacExe(unittest.TestCase):
    def test_space_marine_layout(self):
        tmp = tempfile.mkdtemp()
        try:
            real = os.path.join(tmp, "client_pc", "root", "bin", "pc")
            os.makedirs(real)
            os.makedirs(os.path.join(tmp, "EasyAntiCheat"))
            for f in (os.path.join(tmp, "Warhammer 40000 Space Marine 2.exe"),
                      os.path.join(tmp, "start_protected_game.exe"),
                      os.path.join(real, "Warhammer 40000 Space Marine 2 - Retail.exe")):
                open(f, "wb").close()
            with open(os.path.join(tmp, "EasyAntiCheat", "Settings.json"), "w") as f:
                json.dump({"executable": chr(92).join(["client_pc", "root", "bin", "pc", "Warhammer 40000 Space Marine 2 - Retail.exe"])}, f)
            self.assertEqual(os.path.normpath(O.find_target("1", tmp, "Space Marine 2")), os.path.normpath(real))
            with open(os.path.join(tmp, "EasyAntiCheat", "Settings.json"), "w") as f:
                json.dump({"executable": "../../evil.exe"}, f)              # поза грою — ігнор
            self.assertNotEqual(os.path.normpath(O.find_target("1", tmp, "x")), os.path.normpath(os.path.dirname(tmp)))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class RiskCheck(unittest.TestCase):
    def run_check(self, frames, dur, mangohud=1, ac_risk="EasyAntiCheat"):
        p = main.Plugin.__new__(main.Plugin)
        p.appid, p.game_started, p.frames_ok = "9", time.time() - dur, frames
        p.cur_info = {"mangohud": mangohud}
        p.events = []
        removed = []
        orig = (main.H.load_game, main.H.remove, main.H.save_game)
        main.H.load_game = lambda a: {"enabled": True, "ac_risk": ac_risk}
        main.H.remove = lambda a, log=None: removed.append(a)
        main.H.save_game = lambda a, g: None
        try:
            p._hlx_risk_check()
        finally:
            main.H.load_game, main.H.remove, main.H.save_game = orig
        return removed

    def test_blocked_start_removed(self):
        self.assertEqual(self.run_check(frames=0, dur=60), ["9"])

    def test_played_kept(self):
        self.assertEqual(self.run_check(frames=500, dur=60), [])
        self.assertEqual(self.run_check(frames=0, dur=600), [])
        self.assertEqual(self.run_check(frames=0, dur=60, mangohud=0), [])     # без MangoHud — не знаємо
        self.assertEqual(self.run_check(frames=0, dur=60, ac_risk=""), [])


if __name__ == "__main__":
    unittest.main()
