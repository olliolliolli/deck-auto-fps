"""0.81: обмежувач кадрів OptiScaler на початку кадру (Reflex-подібний)."""
import os
import shutil
import sys
import tempfile
import unittest

import _home  # noqa: E402  1.0: тимчасова домашня тека — до імпорту модулів плагіна
_home.isolate()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "defaults", "bin"))
import hlx  # noqa: E402
import fsr_common as O  # noqa: E402

INI = """[Framerate]
FramerateLimit=auto

[fakenvapi]
ForceReflex=auto
LowLatencyOutput=auto
"""


class LL(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.orig = (hlx.C.CFG_DIR, hlx.C.settings_for)
        hlx.C.CFG_DIR = os.path.join(self.tmp, "cfg")
        self.g = os.path.join(self.tmp, "game")
        os.makedirs(self.g)
        self.ini = os.path.join(self.g, "OptiScaler.ini")
        with open(self.ini, "w") as f:
            f.write(INI)
        hlx.save_game("5", {"enabled": True, "route": "scaler", "install": self.g, "dir": self.g, "proxy": "dxgi.dll",
                            "files": [{"rel": "OptiScaler.ini", "orig": None, "new": "x", "own": True}]})
        self.mode = "45"
        hlx.C.settings_for = lambda a: {"bat_mode": self.mode, "ac_mode": "vrr", "mode": "vrr"}

    def tearDown(self):
        hlx.C.CFG_DIR, hlx.C.settings_for = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def read(self):
        with open(self.ini) as f:
            return f.read()

    def test_base(self):
        self.assertEqual(hlx.ll_base("5", ac=False), 45)
        self.assertIsNone(hlx.ll_base("5", ac=True))                    # VRR — не фіксований
        self.mode = "same"
        self.assertIsNone(hlx.ll_base("5", ac=False))

    def test_apply_and_restore(self):
        g = hlx.load_game("5")
        hlx._apply_ll(g, 45)
        t = self.read()
        self.assertIn("FramerateLimit=45.0", t)
        self.assertIn("ForceReflex=2", t)
        self.assertIn("LowLatencyOutput=7", t)
        self.assertEqual(g["files"][0]["new"], O.sha256(self.ini))     # запис HLX — не «зламано»
        hlx._apply_ll(g, 40)                                            # інший ліміт — prev не перезаписується
        self.assertEqual(g["ll_prev"]["Framerate.FramerateLimit"], "auto")
        hlx._apply_ll(g, None)
        t = self.read()
        self.assertIn("FramerateLimit=0.0", t)
        self.assertIn("ForceReflex=auto", t)
        self.assertNotIn("ll_prev", g)

    def test_set_ll_off_restores(self):
        hlx.set_ll("5", True)
        g = hlx.load_game("5")
        hlx._apply_ll(g, 45)
        hlx.save_game("5", g)
        hlx.set_ll("5", False)
        self.assertIn("LowLatencyOutput=auto", self.read())
        self.assertFalse(hlx.load_game("5")["ll_limit"])


if __name__ == "__main__":
    unittest.main()
