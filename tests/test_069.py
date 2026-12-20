"""0.69: маршрут HLX за вибором гравця в HelixSR, залишки HelixSR не блокують, Control → OptiScaler."""
import json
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

FFX = b"MZ" + b"".join(hlx.FFX_EXPORTS)


class Routes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.orig = (hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, O.find_target)
        hlx.C.HOME = self.home
        hlx.C.CFG_DIR = os.path.join(self.home, "cfg")
        hlx.C.game_facts = lambda a: {}
        pkg = hlx.package("9.9.9")
        for rel, data in ((hlx.HLX_REL, b"H" * 40 + hlx.MAGIC + b"\0" * 16),
                          ("helixsr-scaler/OptiScaler.dll", b"opti"),
                          ("helixsr-scaler/OptiScaler.ini", b"[Upscalers]\nDx12Upscaler=auto\n"),
                          ("helixsr-scaler/OptiScaler/" + hlx.DLL, b"x" * 40 + hlx.MAGIC + b"\0" * 16)):
            os.makedirs(os.path.dirname(os.path.join(pkg, rel)), exist_ok=True)
            with open(os.path.join(pkg, rel), "wb") as f:
                f.write(data)
        O.find_target = lambda appid, inst, name="", args=None: inst

    def tearDown(self):
        hlx.C.HOME, hlx.C.CFG_DIR, hlx.C.game_facts, O.find_target = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def game(self, files, dirs=()):
        g = os.path.join(self.tmp, "lib", "common", "g")
        for rel, data in files.items():
            os.makedirs(os.path.dirname(os.path.join(g, rel)) or g, exist_ok=True)
            with open(os.path.join(g, rel), "wb") as f:
                f.write(data)
        for d in dirs:
            os.makedirs(os.path.join(g, d), exist_ok=True)
        return g

    def test_control_prefers_scaler(self):
        g = self.game({"game.exe": b"MZ", hlx.DLL: FFX, "nvngx_dlss.dll": b"d"})
        self.assertEqual(hlx.assess("3669870", g)["route"], "scaler")
        self.assertEqual(hlx.assess("111", g)["route"], "direct")

    def test_helixsr_preference(self):
        g = self.game({"game.exe": b"MZ", hlx.DLL: FFX, "nvngx_dlss.dll": b"d"})
        sf = os.path.join(self.home, "homebrew", "settings", "HelixSR-Decky", "settings.json")
        os.makedirs(os.path.dirname(sf))
        with open(sf, "w") as f:
            json.dump({"route_preferences": {"steam:222": "optiscaler"}}, f)
        self.assertEqual(hlx.assess("222", g)["route"], "scaler")

    def test_helixsr_leftovers_do_not_block(self):
        g = self.game({"game.exe": b"MZ", "nvngx_dlss.dll": b"d", "OptiScaler/HLX_FSR.log": b"log"},
                      dirs=("HelixSR",))
        st = hlx.install("333", g)
        self.assertEqual(st["route"], "scaler")
        self.assertTrue(os.path.isfile(os.path.join(g, "dxgi.dll")))

    def test_direct_install_rerouted_on_launch(self):
        g = self.game({"game.exe": b"MZ", hlx.DLL: FFX, "nvngx_dlss.dll": b"d"})
        orig = hlx.PREFER_SCALER
        hlx.PREFER_SCALER = set()
        try:
            self.assertEqual(hlx.install("3669870", g)["route"], "direct")
        finally:
            hlx.PREFER_SCALER = orig
        self.assertEqual(hlx.ensure("3669870"), ("dxgi", "hlx-scaler"))   # перевстановлено як OptiScaler
        with open(os.path.join(g, hlx.DLL), "rb") as f:
            self.assertEqual(f.read(), FFX)                                # оригінал гри на місці
        self.assertFalse(os.path.exists(os.path.join(g, hlx.AMD_COPY)))


if __name__ == "__main__":
    unittest.main()
